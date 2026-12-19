"""OctoPrint integration for the Prusa Buddy RME serial protocol.

This module owns lifecycle, API, UI-state, and optional-plugin coordination.
Wire parsing and firmware transport live in smaller independently testable
modules so the serial receive hook stays fast and easy to audit.
"""

from __future__ import absolute_import

import copy
import functools
import hashlib
import os
import queue
import re
import shutil
import tempfile
import threading
import time
import uuid
from urllib.parse import quote

import flask
import octoprint.plugin
from octoprint.access.permissions import Permissions
from octoprint.events import Events
from werkzeug.utils import secure_filename

from .file_service import FileServiceError, RmeFileService
from . import github_firmware
from . import baud_policy
from . import host_compat
from .protocol import (
    MAX_FIRMWARE_SIZE,
    classify_workflow,
    dialog_response_command,
    parse_line,
    toolmap_commands,
    workflow_is_terminal,
)
from .spoolmanager import (
    InternalSpoolBridge,
    SpoolManagerBridge,
    SpoolManagerUnavailable,
    SpoolmanBridge,
    spool_alias,
)
from .storage import StateStore, TransferManifestStore
from .preview import read_preview
from . import object_safety
from .startup_analysis import BackgroundAnalysis
from .progress import progress_command
from . import tool_changes
from . import serial_preview
from .mesh_area import analyze as analyze_mesh_area, is_adaptive_probe
from .completion_snapshot import CompletionSnapshot
from .pause_reason import PauseReason
from .end_move import analyze as analyze_end_move, normalized as normalize_end_move
from .mapping import read_requirements, recommend, validate, compatible, fallback_commands, recent_mapping_valid, loaded_material
from .uploader import FirmwareUploader, UploadError, firmware_metadata
from .live_controls import command as live_control_command
from .firmware_image import validate as validate_firmware_image
from .firmware_cleanup import FlashReceiptStore, cleanup_matches


EXTRUSION_FAULT_WORKFLOWS = frozenset((
    "filament_runout",
    "filament_movement",
    "extrusion_flow_limit",
    "stuck_filament",
))
STUCK_ACTION_WORKFLOWS = frozenset((
    "filament_runout",
    "filament_movement",
    "extrusion_flow_limit",
    "stuck_filament",
))
PRESSURE_ADVANCE_PHASE_WORKFLOWS = frozenset((
    "printer",
    "heating",
    "probing",
    "mmu",
    "filament_load",
    "filament_unload",
    "tool_change",
))
FIRMWARE_RECONNECT_INITIAL_DELAY_SECONDS = 2.0
FIRMWARE_RECONNECT_INTERVAL_SECONDS = 5.0
FIRMWARE_RECONNECT_HANDSHAKE_TIMEOUT_SECONDS = 15.0
FIRMWARE_RECONNECT_TIMEOUT_SECONDS = 180.0


def _retain_extrusion_fault(previous, incoming):
    """Keep the physical cause while the shared M1601 recovery is active."""
    return bool(
        previous.get("workflow") in EXTRUSION_FAULT_WORKFLOWS
        and not workflow_is_terminal(previous)
        and incoming.get("workflow") in ("filament_load", "filament_unload", "tool_change", "printer", "heating", "chamber_temperature")
        and incoming.get("type") in ("progress", "workflow", "notification")
        and (not workflow_is_terminal(incoming)
             or incoming.get("workflow") in ("tool_change", "printer", "heating", "chamber_temperature"))
    )


def api_errors(callback):
    """Translate expected command failures into useful Simple API responses."""
    @functools.wraps(callback)
    def wrapped(*args, **kwargs):
        try:
            return callback(*args, **kwargs)
        except (UploadError, ValueError, RuntimeError) as exc:
            return flask.jsonify({"error": str(exc)}), 409

    return wrapped


class RmeCompatibilityPlugin(
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.ShutdownPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.SimpleApiPlugin,
    octoprint.plugin.BlueprintPlugin,
    octoprint.plugin.EventHandlerPlugin,
):
    """Bridge OctoPrint state and controls to a connected RME Buddy printer."""
    def __init__(self):
        """Initialize only process-local state; OctoPrint injects services later."""
        self._state_lock = threading.RLock()
        self._snapshot_epoch = uuid.uuid4().hex
        self._snapshot_revision = 0
        self._state = self._empty_state()
        self._store = None
        self._manifest_store = None
        self._transfer_directory = None
        self._partial_thread = None
        self._partial_action_lock = threading.Lock()
        self._partial_thread_lock = threading.Lock()
        self._uploader = None
        self._file_service = None
        self._firmware_file_thread = None
        self._firmware_file_cancel = threading.Event()
        self._stop = threading.Event()
        self._keepalive_thread = None
        self._firmware_directory = None
        self._release_lock = threading.Lock()
        self._release_check_after = 0
        self._running_query_sent = False
        self._last_fw_publish = 0
        self._spoolmanager = None
        self._spool_sync_lock = threading.Lock()
        self._spool_sync_pending = None
        self._printer_selection_read = None
        self._expected_provider_events = {}
        self._expected_spoolman_event_until = 0
        self._toolmap_hold_active = False
        self._toolmap_prepare_lock = threading.RLock()
        self._toolmap_defaults_lock = threading.Lock()
        self._toolmap_defaults_generation = 0
        self._startup_analysis = BackgroundAnalysis()
        self._toolmap_review_completed = False
        self._toolmap_review_processing = None
        self._serial_preview = None
        self._toolmap_review_prompt = None
        self._toolmap_validating = False
        self._startup_request = None
        self._startup_reply = None
        self._startup_reply_ready = threading.Event()
        self._startup_preparation_id = None
        self._toolmap_review_records = queue.Queue()
        self._toolmap_review_worker = False
        self._toolmap_review_last_begin = None
        self._toolmap_review_begin_pending = None
        self._toolmap_timer_generation = 0
        self._validator_mapping_lock = threading.Lock()
        self._cancel_reconcile_lock = threading.Lock()
        self._validator_mapping_implementation = None
        self._validator_mapping_signature = None
        self._preflight_gate_started = False
        self._preflight_file_info = None
        self._preflight_start_token = None
        self._preflight_start_ready = False
        self._preflight_cancelled_token = None
        self._startup_boundary_holds = {}
        self._mesh_area_command = None
        self._chamber_job_command = None
        self._completion_snapshot = CompletionSnapshot()
        self._completion_move = None
        self._firmware_verified_source = None
        self._flash_receipt_store = None
        self._firmware_printer_uuid = None
        self._toolmap_preflight_decision = None
        self._print_job_gcode_sent = False
        self._skip_cancel_script = False
        self._stats_supported = None
        self._stats_probe_sent = False
        self._toolmap_supported = None
        self._toolmap_probe_sent = False
        self._priority_controls_sent = set()
        self._firmware_completed_controls = set()
        # Snapshot callbacks use a global revision; queued controls keep their
        # own token so a fresh operator pause can survive a completing resume.
        self._control_revision = 0
        self._priority_control_revisions = {}
        self._firmware_control_boundaries = {"pause": 0, "resume": 0}
        self._resume_confirmed_context = None
        self._resume_advance_pending = False
        self._pause_reason = PauseReason()
        self._rme_comm = None
        self._native_upload_active = False
        self._firmware_action_lock = threading.Lock()
        self._last_storage_publish = 0
        self._native_refresh_lock = threading.Lock()
        self._publish_timer = None
        self._publish_timer_lock = threading.Lock()
        self._configuration_timer = None
        self._configuration_timer_lock = threading.Lock()
        self._configuration_domains = set()
        self._binary_frame_lock = threading.Lock()
        self._binary_session = None
        self._manufacturer_sync_timer = None
        self._manufacturer_sync_timer_lock = threading.Lock()
        self._manufacturer_sync_pending = False
        self._transaction = int(time.time() * 1000) & 0xFFFFFFFF or 1
        self._suppressed_refresh_transactions = {}
        self._provider_firmware_signature = None
        # Provider profile updates use the RME configuration queue, while
        # M865 tool assignments use Marlin's normal command path.  Never let
        # the latter read/rewrite a profile until a FILAMENT QUERY proves the
        # former has committed every field (especially the material family).
        self._pending_provider_profile_sync = None
        self._transfer_conflict_cancel = False
        self._firmware_handoff_started_at = 0
        self._firmware_reconnect_lock = threading.Lock()
        self._firmware_reconnect_timer = None
        self._firmware_reconnect_armed = False
        self._firmware_reconnect_deadline = 0
        self._firmware_reconnect_disconnect_requested = False
        self._firmware_reconnect_connecting = False
        self._connection_generation = 0
        self._active_tool_was_single_tool_default = False
        # XL and INDX park their active tool with P0. The firmware's terminal
        # tool-change event does not currently include a no-tool target, so
        # retain the transmitted intent until that workflow succeeds or fails.
        self._pending_tool_park = False
        # M976 owns several nested heater, probing, MMU load, and unload
        # workflows. Older firmware does not emit a pressure_advance parent
        # event, so retain a synthetic parent from transmission until the
        # command's terminal serial record arrives.
        self._auto_pa_active = False
        self._auto_pa_batch = True
        self._tune_query_pending = False
        self._tune_query_deadline = 0.0
        self._tune_poll_after = 0.0
        self._tune_sequence = None
        self._tune_full_after = 0.0
        self._tune_last_mutation = 0.0
        self._progress_pending_until = 0.0
        self._progress_last_command = None
        self._progress_last_sent = 0.0
        self._retry_file = None
        self._retry_job_path = None
        self._retry_ready = False
        self._retry_running = False

    @staticmethod
    def _empty_state():
        """Build a complete JSON-safe snapshot for the UI and persistence layer."""
        return {
            "host": {"printer_file_origin": host_compat.printer_file_origin()},
            "connected": False,
            "supported": False,
            "session": {
                "active": False, "legacy": True, "last_seq": 0,
                "configuration_revision": 0,
            },
            "machine": {},
            "running_firmware": {},
            "firmware_releases": {"status": "idle", "assets": [], "error": None, "filename": None},
            "toolmap": {"enabled": False, "mapping": {}},
            "lock": {},
            "theme": {},
            "light": {},
            "tune": {},
            "tool_changes": {},
            "filaments": [],
            "manufacturers": {"profiles": [], "loaded": []},
            # M865 loadout metadata is keyed by the firmware's physical tool
            # index. ``active_tool`` combines it with the current logical tool
            # and RME remapping for a browser-ready status indicator.
            "loaded_filaments": [],
            "active_tool": {
                "logical": None,
                "physical": None,
                "material": None,
                "color_name": None,
                "color": None,
                "updated": None,
            },
            "internal_spools": {"next_id": 1, "inventory": [], "selected": {}},
            "stats": {"supported": None, "updated": None, "values": {}},
            "spoolmanager": {
                "available": False,
                "provider": None,
                "status": "not checked",
                "inventory": [],
                "published": [],
                "selected": [],
                "pending_new": None,
                "pending_new_queue": [],
                "pending_provider_sync": None,
                "last_sync": None,
                "error": None,
            },
            "workflow": None,
            "pause": {"active": False, "reason": "", "source": ""},
            "prompt": None,
            "dialog": None,
            "spooljoin": {"supported": None, "entries": []},
            "firmware": {
                "status": "idle",
                "filename": None,
                "size": 0,
                "sha256": None,
                "offset": 0,
                "progress": 0,
                "error": None,
                "staged_path": None,
                "flash_after_stage": False,
                "reconnect_expected": False,
                "recovery_required": False,
                "candidate": False,
                "armed": False,
                "printer_stage_state": "idle",
            },
            "storage": {
                "supported": False, "caps": {}, "path": "/", "entries": [],
                "status": "not checked", "progress": None, "error": None,
                "updated": None, "native_files": [], "download": None,
                "downloads": [], "partial": None,
            },
            "errors": [],
        }

    # -- OctoPrint lifecycle -------------------------------------------------

    def initialize(self):
        # OctoPrint starts serial autoconnect BEFORE StartupPlugin.on_startup.
        # Implementation initialization runs earlier, with settings injected.
        self._install_baud_policy()
        self._configure_auto_baud(startup=True)

    def _install_baud_policy(self):
        self._baud_policy_active = True
        if not baud_policy.install(
            lambda: self._baud_policy_active and self._settings.get_boolean(["auto_highest_baud"])
        ):
            self._logger.warning("RME could not register high-speed AUTO baud candidates")

    def on_startup(self, host, port):
        # Idempotent fallback for hosts which reload plugin implementations.
        # Do not change saved rates here: autoconnect may already be running.
        self._install_baud_policy()

    def _configure_auto_baud(self, startup=False):
        """Migrate the saved low-speed default once, only after RME confirms it.

        This affects the NEXT connection, not the running print/connection.
        On startup, a previously confirmed RME connection returns to AUTO when
        fastest-first mode is enabled. Opting out preserves fixed preferences.
        Explicit manual connections during this process remain untouched.
        """
        known_rme = self._settings.get_boolean(["baud_auto_migrated"])
        if (not self._settings.get_boolean(["auto_highest_baud"])
                or known_rme and not startup or startup and not known_rme):
            return
        try:
            modern = self._settings.global_get(["printerConnection", "preferred", "connector"])
            if modern == "serial":
                params = dict(self._settings.global_get(
                    ["printerConnection", "preferred", "parameters"]) or {})
                params["baudrate"] = 0
                self._settings.global_set(["printerConnection", "preferred", "parameters"], params)
            elif modern:
                return  # Do not change a network/non-serial connector.
            else:
                self._settings.global_set(["serial", "baudrate"], 0)
            self._settings.set_boolean(["baud_auto_migrated"], True)
            self._settings.save()
            self._logger.info("RME next connection set to fastest-first AUTO baud with fallback; current link unchanged")
        except (AttributeError, TypeError, ValueError):
            self._logger.warning("RME could not save AUTO baud preference", exc_info=True)

    def on_after_startup(self):
        """Restore durable UI state and start non-serial background workers."""
        host_compat.install_printer_upload(getattr(self, "_printer", None), self._native_connector_upload)
        self._install_octopod_helper_filter()
        self._cancel_object_implementation()
        data_folder = self.get_plugin_data_folder()
        self._firmware_directory = os.path.join(data_folder, "firmware")
        os.makedirs(self._firmware_directory, exist_ok=True)
        self._download_directory = os.path.join(data_folder, "downloads")
        os.makedirs(self._download_directory, exist_ok=True)
        self._transfer_directory = os.path.join(data_folder, "transfer_sources")
        os.makedirs(self._transfer_directory, exist_ok=True)
        restored_downloads = []
        for stored_name in sorted(os.listdir(self._download_directory)):
            match = re.match(r"^([0-9a-f]{32})--(.+)$", stored_name)
            path = os.path.join(self._download_directory, stored_name)
            if not match or not os.path.isfile(path) or stored_name.endswith(".part"):
                continue
            restored_downloads.append({
                "id": match.group(1), "path": None, "name": match.group(2),
                "stored_name": stored_name, "target": "pi", "status": "ready",
                "size": os.path.getsize(path), "offset": os.path.getsize(path),
                "progress": 100, "error": None,
                "updated": int(os.path.getmtime(path)),
            })
        restored_downloads.sort(key=lambda item: item["updated"])
        with self._state_lock:
            self._state["storage"]["downloads"] = restored_downloads[-20:]
        self._store = StateStore(
            os.path.join(data_folder, "state.json"), self._persistent_snapshot, self._logger
        )
        persisted = self._store.load()
        self._flash_receipt_store = FlashReceiptStore(
            os.path.join(data_folder, "firmware-flash-receipt.json"), self._logger
        )
        self._flash_receipt_store.load()
        self._manifest_store = TransferManifestStore(
            os.path.join(data_folder, "transfer-manifest.json"), self._logger
        )
        interrupted_transfer = self._manifest_store.load()
        retained_source = (
            os.path.realpath(interrupted_transfer.get("source_path"))
            if interrupted_transfer and interrupted_transfer.get("source_path") else None
        )
        for stored_name in os.listdir(self._transfer_directory):
            stored_path = os.path.realpath(
                os.path.join(self._transfer_directory, stored_name)
            )
            if stored_path != retained_source and os.path.isfile(stored_path):
                try:
                    os.unlink(stored_path)
                except OSError:
                    self._logger.warning(
                        "Could not remove stale RME transfer source %s", stored_path
                    )
        with self._state_lock:
            for key in (
                "machine", "toolmap",
                "spoolmanager", "loaded_filaments", "active_tool", "internal_spools",
                "stats",
            ):
                if key in persisted:
                    self._state[key] = persisted[key]
            # These optional commands require fresh firmware advertisement.
            # Cached discovery may come from a different installed firmware.
            self._state['machine'].update(live_controls=0, live_chamber=0, live_dock_fan=0)
            # An uncertain raw receiver is a durable safety condition. An
            # OctoPrint restart is not evidence that the printer left binary
            # mode, so retain the lock and warning until printer reboot proof.
            persisted_firmware = persisted.get("firmware") or {}
            if persisted_firmware.get("recovery_required"):
                self._state["firmware"].update(persisted_firmware)
                self._state["firmware"].update(
                    status="error", recovery_required=True,
                    error=(
                        "Printer communication is locked after an unconfirmed "
                        "binary transfer. Power-cycle the printer, then confirm "
                        "the reboot in RME settings. No RME commands will be sent."
                    ),
                )
            elif persisted_firmware.get("status") in ("ready", "staged"):
                self._state["firmware"].update(persisted_firmware)
                self._state["firmware"]["status"] = "ready"
                self._state["firmware"]["error"] = None
            # A one-click flash request is deliberately process-local. Never
            # carry a bootloader handoff intent across an OctoPrint restart.
            self._state["firmware"]["flash_after_stage"] = False
            if interrupted_transfer:
                self._state["storage"]["partial"] = self._public_manifest(
                    interrupted_transfer, status="interrupted"
                )
        self._store.start()
        self._uploader = FirmwareUploader(
            self._send_command, self._firmware_state_changed, self._logger
        )
        self._file_service = RmeFileService(
            self._send_command, self._logger,
            send_binary=self._send_binary_frame,
            begin_binary=self._begin_binary_transport,
            end_binary=self._end_binary_transport,
        )
        self._spoolmanager_bridge = SpoolManagerBridge(self._plugin_manager, self._logger)
        self._spoolman_bridge = SpoolmanBridge(self._plugin_manager, self._logger)
        self._internal_spool_bridge = InternalSpoolBridge(
            self._state, self._state_lock, self._logger
        )
        self._spoolmanager, _ = self._resolve_spool_provider()
        self._stop.clear()
        self._keepalive_thread = threading.Thread(
            target=self._keepalive_loop, name="rme-keepalive", daemon=True
        )
        self._keepalive_thread.start()
        self._defer(self._sync_spoolmanager, True)
        self._logger.info("RME Compatibility initialized")

    def on_shutdown(self):
        self._baud_policy_active = False
        self._completion_snapshot.reset()
        # A disabled/reloaded plugin must never strand OctoPrint's counted job
        # hold. In-flight prints remain under OctoPrint's normal control.
        self._release_toolmap_hold()
        self._stop.set()
        self._cancel_firmware_reconnect()
        with self._publish_timer_lock:
            if self._publish_timer:
                self._publish_timer.cancel()
                self._publish_timer = None
        with self._configuration_timer_lock:
            if self._configuration_timer:
                self._configuration_timer.cancel()
                self._configuration_timer = None
        with self._manufacturer_sync_timer_lock:
            if self._manufacturer_sync_timer:
                self._manufacturer_sync_timer.cancel()
                self._manufacturer_sync_timer = None
        if self._uploader and self._uploader.busy:
            self._uploader.cancel()
        self._firmware_file_cancel.set()
        if self._file_service:
            with self._state_lock:
                firmware_transfer = self._state["firmware"].get("status") in (
                    "starting", "uploading", "verifying"
                )
            if firmware_transfer:
                self._file_service.cancel()
            self._file_service.reset("OctoPrint is shutting down")
        if self._keepalive_thread:
            self._keepalive_thread.join(timeout=2)
        if self._store:
            self._store.stop()

    def get_settings_defaults(self):
        return {
            "auto_highest_baud": True,
            "baud_auto_migrated": False,
            "auto_open_session": True,
            "firmware_auto_check": True,
            "firmware_variant": "",
            "dashboard_rme_progress": True,
            "dashboard_rme_bar": True,
            "dashboard_tool_changes": True,
            "dashboard_dock_fan": False,
            "dashboard_heatbreak_fan": False,
            "dashboard_part_fan_rpm": False,
            "dashboard_controller_fan": False,
            "dashboard_heatbreak_temp": False,
            "dashboard_buddy_mcu": False,
            "dashboard_buddy_board": False,
            "dashboard_head_mcu": False,
            "dashboard_head_board": False,
            "dashboard_head_ambient": False,
            "dashboard_chamber_temp": False,
            "legacy_notifications": False,
            "auto_machine_profile": True,
            "prompt_toolmap_on_print": True,
            "default_toolmap": {},
            "default_toolmap_enabled": True,
            "toolmap_timeout_seconds": 120,
            "spoolmanager_enabled": True,
            "spool_provider": "auto",
            "spoolmanager_default_weight": 1000,
            "spoolmanager_default_diameter": 1.75,
            "spoolmanager_default_density": 1.24,
        }

    def get_assets(self):
        return {
            "js": ["js/passive_tools.js", "js/ui_performance.js", "js/rme_compatibility.js"],
            "css": ["css/rme_compatibility.css"],
        }

    def get_template_configs(self):
        return [
            {
                "type": "navbar",
                "template": "rme_compatibility_navbar.jinja2",
                "custom_bindings": True,
                "classes": ["dropdown", "rme-navbar"],
                "styles": ["display: none"],
                "data_bind": "visible: navbarVisible",
            },
            {
                "type": "navbar",
                "template": "rme_compatibility_light_navbar.jinja2",
                "suffix": "_light",
                "custom_bindings": True,
                "classes": ["rme-chamber-light-navbar"],
                "styles": ["display: none"],
                "data_bind": "visible: chamberLightAvailable",
            },
            {"type": "tab", "name": "RME", "custom_bindings": True},
            {"type": "tab", "name": "Object overview", "suffix": "_objects",
             "template": "rme_compatibility_objects.jinja2", "custom_bindings": True},
            {"type": "settings", "name": "RME Compatibility", "custom_bindings": True},
        ]

    def is_template_autoescaped(self):
        return True

    def get_update_information(self):
        """Expose stable and beta release channels to OctoPrint Software Update.

        Stable accepts releases targeting ``main``. Beta additionally accepts
        GitHub prereleases targeting ``beta``, allowing development builds to
        be tested without offering them to stable installations.
        """
        return {
            "rme_compatibility": {
                "displayName": "RME Compatibility",
                "displayVersion": self._plugin_version,
                "type": "github_release",
                "user": "Rylan-Meilutis",
                "repo": "OctoPrint-RME-Compatibility",
                "current": self._plugin_version,
                # Compare the full PEP 440 version so b1, b2, and later beta
                # builds are not collapsed to the same 0.1.0 base release.
                "release_compare": "python",
                "force_base": False,
                # The plugin registers assets, blueprints, serial hooks, and
                # background services that must be initialized by the server.
                "restart": "octoprint",
                "stable_branch": {
                    "name": "Stable",
                    "branch": "main",
                    "commitish": ["main"],
                },
                "prerelease_branches": [
                    {
                        "name": "Beta",
                        "branch": "beta",
                        "commitish": ["beta", "main"],
                    }
                ],
                "pip": (
                    "https://github.com/Rylan-Meilutis/OctoPrint-RME-Compatibility/"
                    "archive/{target_version}.zip"
                ),
            }
        }

    def is_api_protected(self):
        return True

    def is_blueprint_csrf_protected(self):
        return True

    def get_api_commands(self):
        return {
            "discover": [],
            "open_session": [],
            "query_dialog": [],
            "select_indx_slot": ["slot"],
            "respond": ["action"],
            "stuck": ["action"],
            "apply_toolmap": ["mapping", "enabled"],
            "respond_preflight": ["id", "stage", "action"],
            "cancel_object": ["id", "file", "job_id"],
            "reset_toolmap": [],
            "apply_machine_profile": [],
            "query_controls": [],
            "query_spooljoin": [],
            "add_spooljoin": ["from", "to"],
            "reset_spooljoin": [],
            "ui_control": ["action", "value"],
            "lock_now": [],
            "lock_unlock": ["pin"],
            "set_lock": ["pin", "timeout", "serial", "enabled"],
            "set_theme": ["colors"],
            "set_temp_lights": ["screen", "chamber", "status"],
            "set_persistent_lights": ["screen", "chamber", "status"],
            "set_chamber_light_mode": ["mode"],
            "query_chamber_light": [],
            "set_print_override": ["kind", "value"],
            "set_filament": ["slot", "name", "nozzle", "preheat", "bed", "visible"],
            "stage_firmware": ["filename"],
            "check_firmware_releases": [],
            "download_firmware_release": ["id"],
            "stage_and_flash_firmware": ["filename"],
            "stage_octoprint_firmware": ["path"],
            "stage_and_flash_octoprint_firmware": ["path"],
            "unstage_firmware": [],
            "refresh_firmware_status": [],
            "cancel_firmware": [],
            "recover_transfer": [],
            "flash_firmware": [],
            "confirm_printer_reboot": [],
            "delete_firmware": ["filename"],
            "delete_firmware_copies": ["filenames"],
            "sync_spoolmanager": [],
            "refresh_spool_inventory": [],
            "sync_filaments_from_printer": [],
            "sync_filaments_to_printer": [],
            "confirm_provider_sync": [],
            "cancel_provider_sync": [],
            "select_spool": ["tool", "database_id"],
            "deselect_spool": ["tool"],
            "apply_spool_selections": ["selections"],
            "begin_new_spool": ["tool"],
            "activate_pending_spool": ["tool"],
            "create_spool": ["display_name", "material", "color", "total_weight"],
            "create_native_spool": ["tool", "spool"],
            "cancel_new_spool": [],
            "touch_toolmap": [],
            "storage_caps": [],
            "storage_list": ["path"],
            "storage_mkdir": ["path"],
            "storage_rename": ["path", "destination"],
            "storage_delete": ["path"],
            "storage_delete_many": ["paths", "recursive"],
            "storage_print": ["path"],
            "storage_flash": ["path"],
            "storage_download": ["path", "target"],
            "storage_download_delete": ["id"],
            "partial_resume": [],
            "partial_defer": [],
            "partial_discard": [],
            "partial_cleanup": ["path"],
        }

    def on_api_get(self, request):
        if not Permissions.STATUS.can():
            flask.abort(403)
        return flask.jsonify(self._public_state())

    @api_errors
    def on_api_command(self, command, data):
        if not Permissions.CONTROL.can():
            flask.abort(403)
        if command == "discover":
            self._send_command("@RME MACHINE QUERY")
        elif command == "open_session":
            self._open_session()
        elif command == "query_dialog":
            self._send_priority_service("@RME DIALOG QUERY", "dialog_query")
        elif command == "select_indx_slot":
            slot = str(data["slot"])
            with self._state_lock:
                prompt = self._state.get("prompt") or {}
                capacity = int(self._state["machine"].get("tool_capacity", 0))
                selecting = prompt.get("slot_selection", False)
            if not selecting or not re.fullmatch(r"\d+", slot) or not 0 <= int(slot) < capacity:
                raise ValueError("No active INDX slot selection or invalid slot")
            self._send_priority_services([
                "@RME INDX SLOT SELECT slot=%d" % int(slot),
                "@RME DIALOG QUERY", "@RME SESSION QUERY",
            ], "indx_slot_selection")
        elif command == "respond":
            with self._state_lock:
                if self._auto_pa_active and str(data["action"]).lower() == "abort":
                    self._pa_abort_requested = True
            self._send_priority_services([
                dialog_response_command(data["action"]),
                "@RME DIALOG QUERY",
            ], "dialog_response")
        elif command == "stuck":
            action = str(data["action"]).upper()
            if action not in ("CONTINUE", "UNLOAD", "ABORT", "QUERY"):
                flask.abort(400, description="Invalid stuck-filament action")
            self._send_priority_service(
                "@RME STUCK %s" % action, "stuck_response"
            )
        elif command == "cancel_object":
            if not getattr(Permissions, "PRINT", Permissions.CONTROL).can():
                flask.abort(403)
            implementation = self._cancel_object_implementation()
            if implementation is None:
                raise ValueError("A compatible Cancel Object plugin is required")
            context = self._object_context()
            if not context.get("active") or not context.get("job_id") or data["file"] != context.get("file") or data["job_id"] != context.get("job_id"):
                raise ValueError("This object selection belongs to another print; refresh before cancelling")
            entries = [row for row in implementation.object_list if row.get("id") == data["id"]]
            if len(entries) != 1:
                raise ValueError("No unique Cancel Object mapping; refresh before cancelling")
            error = self._object_cancel_error(entries[0]["object"], data["job_id"])
            if error:
                raise ValueError(error)
            implementation.cancel_object(data["id"])
        elif command == "respond_preflight":
            self._respond_preflight(data)
        elif command == "apply_toolmap":
            prompt = self._toolmap_review_prompt or self._state.get("prompt") or {}
            if prompt.get("review_id") and data.get("review_id") != prompt["review_id"]:
                raise ValueError("This mapping review belongs to a different print; refresh before confirming")
            self._apply_toolmap(data["mapping"], bool(data["enabled"]), release_hold=True, fallbacks=data.get("fallbacks"))
        elif command == "reset_toolmap":
            if self._serial_preview:
                raise ValueError("Complete printer checks before changing mapping")
            if (self._state.get("prompt") or {}).get("spooljoin_review"):
                raise ValueError("Confirm the per-print fallback review before continuing")
            self._validate_material_mapping({}, False)
            self._send_commands(["@RME TOOLMAP RESET", "@RME TOOLMAP QUERY"])
            self._configure_validator_mapping({})
            self._release_toolmap_hold()
        elif command == "apply_machine_profile":
            if not Permissions.SETTINGS.can():
                flask.abort(403)
            self._apply_machine_profile()
        elif command == "query_controls":
            self._schedule_configuration_refresh("all")
        elif command == "query_spooljoin":
            self._schedule_configuration_refresh("spooljoin")
        elif command in ("add_spooljoin", "reset_spooljoin"):
            with self._state_lock:
                if self._state["spooljoin"].get("supported") is not True:
                    raise ValueError("SpoolJoin support has not been confirmed")
                capacity = int(self._state["machine"].get("tool_capacity", 0))
            if command == "add_spooljoin":
                source, target = str(data["from"]), str(data["to"])
                if not all(re.fullmatch(r"\d+", v) and int(v) < capacity for v in (source, target)) or source == target:
                    raise ValueError("Select two different valid physical tools")
                frame = "@RME SPOOLJOIN ADD from=%d to=%d" % (int(source), int(target))
            else:
                frame = "@RME SPOOLJOIN RESET"
            self._send_commands([self._with_transaction(frame), "@RME SPOOLJOIN QUERY"])
        elif command == "ui_control":
            action = str(data["action"]).upper()
            value = int(data.get("value", 0))
            if action == "ENCODER":
                if value == 0 or value < -100 or value > 100:
                    flask.abort(400, description="Encoder movement must be -100 through 100, excluding zero")
                frame = "@RME UI ENCODER %d" % value
            elif action in ("CLICK", "BACK", "HOME"):
                frame = "@RME UI %s" % action
            else:
                flask.abort(400, description="Invalid remote UI action")
            self._send_commands(["@RME UI ENABLE 1", frame])
        elif command == "lock_now":
            self._send_command(self._with_transaction("@RME LOCK NOW"))
        elif command == "lock_unlock":
            pin = str(data["pin"])
            if not pin.isdigit() or len(pin) < 4 or len(pin) > 9:
                flask.abort(400, description="PIN must contain 4 through 9 digits")
            self._send_command(self._with_transaction(
                "@RME LOCK UNLOCK pin=%s digits=%d" % (pin, len(pin))
            ))
        elif command == "set_lock":
            pin = str(data["pin"])
            timeout = int(data["timeout"])
            serial = 1 if bool(data["serial"]) else 0
            enabled = 1 if bool(data["enabled"]) else 0
            if not pin.isdigit() or len(pin) < 4 or len(pin) > 9:
                flask.abort(400, description="PIN must contain 4 through 9 digits")
            if timeout < 0 or timeout > 65535:
                flask.abort(400, description="Lock timeout must be 0 through 65535 seconds")
            self._send_command(self._with_transaction(
                "@RME LOCK SET pin=%s digits=%d timeout=%d serial=%d enabled=%d"
                % (pin, len(pin), timeout, serial, enabled)
            ))
        elif command == "set_theme":
            colors = data["colors"]
            keys = ("primary", "progress", "warning", "error", "image")
            if not isinstance(colors, dict) or any(
                key not in colors or not self._valid_color(colors[key]) for key in keys
            ):
                flask.abort(400, description="All theme colors must use #RRGGBB")
            self._send_command(self._with_transaction(
                "@RME THEME SET " + " ".join("%s=%s" % (key, colors[key]) for key in keys)
            ))
        elif command == "set_temp_lights":
            values = [int(data[key]) for key in ("screen", "chamber", "status")]
            if any(value < 0 or value > 100 for value in values):
                flask.abort(400, description="Light brightness must be 0 through 100")
            self._send_command(self._with_transaction(
                "@RME LIGHT TEMP screen=%d chamber=%d status=%d" % tuple(values)
            ))
        elif command == "set_persistent_lights":
            values = [int(data[key]) for key in ("screen", "chamber", "status")]
            if any(not self._valid_packed_brightness(value) for value in values):
                flask.abort(400, description="Each packed light-state byte must be 0 through 100")
            self._send_command(self._with_transaction(
                "@RME LIGHT SET screen=0x%08X chamber=0x%08X status=0x%08X" % tuple(values)
            ))
        elif command == "set_print_override":
            self._set_print_override(data)
        elif command == "set_chamber_light_mode":
            mode = str(data["mode"]).lower()
            with self._state_lock:
                modern_light = self._state["machine"].get("tune") == 1
            if modern_light:
                self._set_print_override({"kind": "light", "value": {"off": 0, "temporary": 1, "latched": 2}.get(mode, -1)})
                return flask.jsonify({"ok": True})
            if mode == "temporary":
                # A settings-free M154 is RME's normal activity wake. It uses
                # the configured Active brightness and expires through the
                # configured Active/Idle timeouts without mutating settings.
                self._send_commands(["M154", "@RME LIGHT QUERY"])
            elif mode == "latched":
                self._send_command(self._with_transaction(
                    "@RME LIGHT HOLD active=1"
                ))
            elif mode == "off":
                # Release the session hold, then explicitly hand the idle
                # lighting state machine an idle ping so this press turns the
                # temporary/latched light off immediately. A final snapshot
                # keeps the icon authoritative even when the hold was already
                # released automatically by local interaction.
                self._send_commands([
                    self._with_transaction("@RME LIGHT HOLD active=0"),
                    "M153",
                    "@RME LIGHT QUERY",
                ])
            else:
                flask.abort(400, description="Invalid chamber light mode")
        elif command == "query_chamber_light":
            self._send_command("@RME LIGHT QUERY")
        elif command == "set_filament":
            _, provider_name = self._active_spool_provider()
            if provider_name in ("spoolmanager", "spoolman"):
                flask.abort(
                    409,
                    description="Firmware filament slots are managed by %s"
                    % ("SpoolManager" if provider_name == "spoolmanager" else "Spoolman"),
                )
            slot = int(data["slot"])
            name = str(data["name"])
            temperatures = [int(data[key]) for key in ("nozzle", "preheat", "bed")]
            visible = 1 if bool(data["visible"]) else 0
            if slot < 0 or slot > 7 or not name or len(name) > 7 or " " in name:
                flask.abort(400, description="Filament needs slot 0-7 and a 1-7 character name without spaces")
            if any(value < 0 or value > 500 for value in temperatures):
                flask.abort(400, description="Filament temperatures must be 0 through 500 C")
            base = self._firmware_filament_base(data.get("base") or name)
            self._send_command(self._with_transaction(
                "@RME FILAMENT SET slot=%d name=%s material=%s base=%s nozzle=%d preheat=%d bed=%d visible=%d"
                % (
                    slot, name, base, base, temperatures[0], temperatures[1],
                    temperatures[2], visible,
                )
            ))
        elif command == "check_firmware_releases":
            self._release_check_after = 0
            self._start_release_task(variant_override=data.get("variant"))
        elif command == "download_firmware_release":
            if not Permissions.ADMIN.can():
                flask.abort(403)
            self._start_release_task(str(data["id"]), variant_override=data.get("variant"))
        elif command == "stage_firmware":
            self._start_firmware_upload(data["filename"])
        elif command == "stage_and_flash_firmware":
            self._start_firmware_upload(data["filename"], flash_after_stage=True)
        elif command == "stage_octoprint_firmware":
            self._start_octoprint_firmware_upload(data["path"])
        elif command == "stage_and_flash_octoprint_firmware":
            self._start_octoprint_firmware_upload(
                data["path"], flash_after_stage=True
            )
        elif command == "unstage_firmware":
            self._unstage_firmware()
        elif command == "cancel_firmware":
            self._firmware_file_cancel.set()
            if self._uploader:
                self._uploader.cancel()
            with self._state_lock:
                firmware_status = self._state["firmware"].get("status")
                file_firmware_active = firmware_status in (
                    "starting", "uploading", "verifying", "canceling"
                )
            if firmware_status == "queued":
                # Do not abort the unrelated USB operation currently ahead of
                # this transfer. The queued worker will observe this before its
                # first WRITE_BEGIN command.
                self._firmware_file_cancel.set()
                self._firmware_state_changed(status="canceling")
            if file_firmware_active and self._file_service and self._file_service.busy:
                self._file_service.cancel()
        elif command == "recover_transfer":
            self._stop_transfer_for_recovery()
        elif command == "flash_firmware":
            self._flash_firmware()
        elif command == "confirm_printer_reboot":
            if self._clear_transport_recovery("user confirmed printer reboot"):
                try:
                    operational = bool(self._printer and self._printer.is_operational())
                except Exception:
                    operational = False
                if operational:
                    self._defer(self._send_command, "@RME MACHINE QUERY")
        elif command == "delete_firmware":
            self._delete_firmware(data["filename"])
        elif command == "refresh_firmware_status":
            self._require_print_idle("Firmware status refresh")
            self._require_storage()
            self._reconcile_firmware_stage()
        elif command == "delete_firmware_copies":
            self._delete_firmware_copies(data["filenames"])
        elif command == "sync_spoolmanager":
            self._sync_filaments_to_printer()
        elif command == "refresh_spool_inventory":
            self._refresh_spool_inventory()
        elif command == "sync_filaments_from_printer":
            self._sync_filaments_from_printer()
        elif command in ("sync_filaments_to_printer", "confirm_provider_sync"):
            self._sync_filaments_to_printer()
        elif command == "cancel_provider_sync":
            self._sync_filaments_from_printer()
        elif command == "select_spool":
            self._select_spool_from_octoprint(data["tool"], data["database_id"])
        elif command == "deselect_spool":
            self._deselect_spool_from_octoprint(data["tool"])
        elif command == "apply_spool_selections":
            self._apply_spool_selections(data["selections"])
        elif command == "begin_new_spool":
            self._begin_new_spool(data["tool"])
        elif command == "activate_pending_spool":
            self._activate_pending_spool(data["tool"])
        elif command == "create_spool":
            self._create_spool(data)
        elif command == "create_native_spool":
            self._tool_index(data["tool"])
            provider, provider_name = self._active_spool_provider()
            if provider_name != "spoolmanager":
                raise ValueError("SpoolManager is not the active inventory provider")
            created = provider.create_native(data["spool"])
            self._refresh_provider_clients(provider)
            self._refresh_spool_inventory()
            result = self._public_state()
            result["created_spool"] = created
            return flask.jsonify(result)
        elif command == "cancel_new_spool":
            self._cancel_pending_spool()
        elif command == "touch_toolmap":
            self._pause_toolmap_timeout()
        elif command == "storage_caps":
            self._initialize_storage()
        elif command == "storage_list":
            self._refresh_storage(data["path"])
        elif command == "storage_mkdir":
            if not getattr(Permissions, "FILES_UPLOAD", Permissions.CONTROL).can():
                flask.abort(403)
            self._storage_mutation("MKDIR", data["path"])
        elif command == "storage_rename":
            if not getattr(Permissions, "FILES_DELETE", Permissions.CONTROL).can():
                flask.abort(403)
            self._storage_mutation("RENAME", data["path"], data["destination"])
        elif command == "storage_delete":
            if not getattr(Permissions, "FILES_DELETE", Permissions.CONTROL).can():
                flask.abort(403)
            self._storage_mutation("DELETE", data["path"])
        elif command == "storage_print":
            if not getattr(Permissions, "PRINT", Permissions.CONTROL).can():
                flask.abort(403)
            self._storage_mutation("PRINT", data["path"])
        elif command == "storage_flash":
            self._storage_mutation("FLASH", data["path"])
        elif command == "storage_download":
            permission = getattr(Permissions, "FILES_DOWNLOAD", Permissions.STATUS)
            if not permission.can():
                flask.abort(403)
            self._start_storage_download(data["path"], data["target"], data.get("request_id"))
        elif command == "storage_delete_many":
            if not getattr(Permissions, "FILES_DELETE", Permissions.CONTROL).can():
                flask.abort(403)
            self._storage_delete_paths(data["paths"], data["recursive"])
        elif command == "storage_download_delete":
            if not getattr(Permissions, "FILES_DELETE", Permissions.CONTROL).can():
                flask.abort(403)
            self._delete_storage_download(data["id"])
        elif command == "partial_resume":
            self._resume_partial_transfer()
        elif command == "partial_defer":
            self._defer_partial_transfer()
        elif command == "partial_discard":
            self._discard_partial_transfer()
        elif command == "partial_cleanup":
            if not getattr(Permissions, "FILES_DELETE", Permissions.CONTROL).can():
                flask.abort(403)
            self._cleanup_named_partial(data["path"])
        return flask.jsonify(self._public_state())

    @staticmethod
    def file_extension_hook(*args, **kwargs):
        """Expose RME firmware and Buddy dumps in OctoPrint's Files UI."""
        return {"model": {"rme_artifact": ["bbf", "bin"]}}

    @octoprint.plugin.BlueprintPlugin.route("/object-preview", methods=["GET"])
    def object_preview(self):
        if not Permissions.STATUS.can():
            flask.abort(403)
        file_info = (self._printer.get_current_data().get("job") or {}).get("file") or {}
        path = file_info.get("path")
        if file_info.get("origin") != "local" or not path or not path.lower().endswith((".gcode", ".gco")):
            return flask.jsonify(error="Select a local text G-code file first."), 409
        result = read_preview(self._file_manager.path_on_disk("local", path))
        result["file"] = path
        self._cancel_object_implementation()
        context = self._object_context()
        index = object_safety.read_index(self._file_manager.path_on_disk("local", path))
        result["job_id"] = context.get("job_id")
        result["filepos"] = context.get("position")
        result["active"] = context.get("active", False) and context.get("file") == path
        drawn = {row["name"] for row in result["objects"]}
        result["objects"].extend(dict(name=name, segments=[]) for name in index if name not in drawn)
        for row in result["objects"]:
            row["safety_reason"] = (index.get(row["name"]) or {}).get("reason")
            row.update(object_safety.status(index.get(row["name"]), context.get("position"), result["active"]))
        if not index:
            result.setdefault("warnings", []).append("Enable object start/stop labels in the slicer to cancel objects safely.")
        return flask.jsonify(result)

    def _object_context(self):
        """Read the real streaming-file identity/position, never a percentage."""
        data = self._printer.get_current_data()
        selected = (data.get("job") or {}).get("file") or {}
        path = selected.get("path")
        if selected.get("origin") != "local" or not path:
            return {}
        disk = self._file_manager.path_on_disk("local", path)
        comm = host_compat.serial_comm(self._printer, self._rme_comm)
        current = getattr(comm, "_currentFile", None)
        if current is None or not all(callable(getattr(current, method, None)) for method in ("getFilename", "getStartTime", "getFilepos")):
            return dict(file=path, disk=disk, active=False)
        if os.path.realpath(current.getFilename()) != os.path.realpath(disk):
            return dict(file=path, disk=disk, active=False)
        started = current.getStartTime()
        position = current.getFilepos()
        if not isinstance(position, int) or isinstance(position, bool) or position < 0:
            position = None
        active = bool(self._printer.is_printing() or self._printer.is_paused()) and started is not None
        identity = repr((os.path.realpath(disk), started, object_safety.fingerprint(disk)))
        return dict(file=path, disk=disk, active=active, position=position,
                    job_id=hashlib.sha256(identity.encode("utf8")).hexdigest() if active else None)

    def _object_cancel_error(self, name, expected_job_id=None):
        try:
            context = self._object_context()
            if expected_job_id is not None and context.get("job_id") != expected_job_id:
                return "The active print changed; refresh object selection"
            rows = object_safety.read_index(context["disk"]) if context.get("disk") else {}
            fresh = self._object_context()
            if context.get("job_id") != fresh.get("job_id"):
                return "The active print changed; refresh object selection"
            return object_safety.status(rows.get(name), fresh.get("position"), fresh.get("active", False))["reason"]
        except (OSError, ValueError, AttributeError, TypeError):
            self._logger.warning("Could not verify cancellation boundaries", exc_info=True)
            return "Object boundaries or the current print position could not be verified"

    def _cancel_object_implementation(self):
        info = getattr(getattr(self, "_plugin_manager", None), "plugins", {}).get("cancelobject")
        implementation = getattr(info, "implementation", None)
        if implementation is None:
            return None
        enabled = lambda: bool(self._state.get("supported") and self._state.get("connected"))
        if not object_safety.install(implementation, enabled, self._object_cancel_error):
            return None
        return implementation

    def object_atcommand_queuing_hook(self, comm_instance, phase, command, parameters, *args, **kwargs):
        if phase != "queuing" or not self._state.get("supported"):
            return
        implementation = self._cancel_object_implementation()
        if implementation and str(command).lower() == str(implementation.reptag).lower() + "stop":
            object_safety.stop_span(implementation)

    @octoprint.plugin.BlueprintPlugin.route("/selected-spools", methods=["GET"])
    @octoprint.plugin.BlueprintPlugin.route("/filament-report", methods=["GET"])
    def filament_report(self):
        """Expose a stable, read-only loadout document for slicer polling.

        OrcaSlicer or another authenticated OctoPrint client can poll this URL
        with its normal API key. It intentionally contains no mutation surface.
        """
        if not Permissions.STATUS.can():
            flask.abort(403)
        return flask.jsonify(self._filament_report())

    @octoprint.plugin.BlueprintPlugin.route("/storage/download", methods=["POST"])
    @api_errors
    def download_storage_file(self):
        """Start a progress-reporting printer-to-Pi download job."""
        permission = getattr(Permissions, "FILES_DOWNLOAD", Permissions.STATUS)
        if not permission.can():
            flask.abort(403)
        data = flask.request.get_json(silent=True) or {}
        job = self._start_storage_download(
            data.get("path", ""), data.get("target", "pi"), data.get("request_id")
        )
        response = flask.jsonify({"job": job, "state": self._public_state()})
        response.status_code = 202
        return response

    @octoprint.plugin.BlueprintPlugin.route(
        "/storage/downloads/<job_id>", methods=["GET"]
    )
    @api_errors
    def serve_storage_download(self, job_id):
        """Serve a completed Pi copy without touching the serial connection."""
        permission = getattr(Permissions, "FILES_DOWNLOAD", Permissions.STATUS)
        if not permission.can():
            flask.abort(403)
        with self._state_lock:
            item = next(
                (
                    entry
                    for entry in self._state["storage"].get("downloads", [])
                    if entry.get("id") == job_id
                ),
                None,
            )
        if item is None:
            flask.abort(404)
        path = os.path.join(self._download_directory, item["stored_name"])
        if not os.path.isfile(path):
            flask.abort(404)
        return flask.send_file(
            path, mimetype="application/octet-stream", as_attachment=True,
            download_name=item["name"], conditional=True,
        )

    @octoprint.plugin.BlueprintPlugin.route("/storage/upload", methods=["POST"])
    @api_errors
    def upload_storage_file(self):
        """Upload a browser file to USB using verified, atomic RME writes."""
        if not Permissions.CONTROL.can() or not getattr(
            Permissions, "FILES_UPLOAD", Permissions.CONTROL
        ).can():
            flask.abort(403)
        self._require_storage()
        uploaded = flask.request.files.get("file")
        path_suffix = self._settings.global_get(["server", "uploads", "pathSuffix"]) or "path"
        name_suffix = self._settings.global_get(["server", "uploads", "nameSuffix"]) or "name"
        spooled_path = flask.request.values.get("file." + path_suffix)
        original_name = uploaded.filename if uploaded is not None else flask.request.values.get("file." + name_suffix)
        directory = flask.request.values.get("path", "/")
        if not original_name or (uploaded is None and not spooled_path):
            return flask.jsonify({"error": "A file is required"}), 400
        filename = os.path.basename(str(original_name).replace("\\", "/"))
        if filename in ("", ".", ".."):
            return flask.jsonify({"error": "The upload filename is invalid"}), 400
        remote_path = self._join_storage_path(directory, filename)
        descriptor, temporary = tempfile.mkstemp(
            prefix=".rme-storage-", suffix=".tmp", dir=self.get_plugin_data_folder()
        )
        os.close(descriptor)
        try:
            if uploaded is not None:
                uploaded.save(temporary)
            else:
                shutil.copyfile(spooled_path, temporary)
            maximum = int(self._state["storage"].get("caps", {}).get("max_size", 1024 ** 3))
            size = os.path.getsize(temporary)
            if size > maximum:
                return flask.jsonify({"error": "File exceeds the printer USB limit"}), 413
            self._set_storage_status("uploading", progress=0, error=None)
            try:
                self._write_file_with_manifest(
                    temporary, remote_path, kind="file", progress=self._storage_progress
                )
                self._set_storage_status("ready", progress=100, error=None)
                self._defer(self._refresh_storage_after_change, directory)
            except Exception as exc:
                self._set_storage_status("error", progress=None, error=str(exc))
                raise
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return flask.jsonify(self._public_state())

    # A separate multipart route is needed for browser-to-Pi BBF upload.
    @octoprint.plugin.BlueprintPlugin.route("/firmware", methods=["POST"])
    @api_errors
    def upload_firmware(self):
        """Store one browser-uploaded BBF and return machine-readable errors."""
        if not Permissions.CONTROL.can():
            flask.abort(403)
        self._require_print_idle("Firmware uploads")
        uploaded = flask.request.files.get("file")
        upload_path_suffix = self._settings.global_get(
            ["server", "uploads", "pathSuffix"]
        ) or "path"
        upload_name_suffix = self._settings.global_get(
            ["server", "uploads", "nameSuffix"]
        ) or "name"
        spooled_path = flask.request.values.get("file." + upload_path_suffix)
        spooled_name = flask.request.values.get("file." + upload_name_suffix)

        # OctoPrint's UploadStorageFallbackHandler replaces larger multipart
        # files with trusted file.path/file.name fields and removes the entry
        # from request.files. Reserved-field protection in that handler keeps
        # clients from forging an arbitrary server-side path.
        original_name = uploaded.filename if uploaded is not None else spooled_name
        if not original_name or (uploaded is None and not spooled_path):
            return flask.jsonify({"error": "A .bbf file is required"}), 400
        filename = secure_filename(original_name)
        if not filename or not filename.lower().endswith(".bbf"):
            return flask.jsonify({"error": "Only .bbf firmware files are accepted"}), 400
        destination = self._firmware_path(filename)
        descriptor, temporary = tempfile.mkstemp(
            prefix=".rme-upload-", suffix=".tmp", dir=self._firmware_directory
        )
        os.close(descriptor)
        try:
            if uploaded is not None:
                uploaded.save(temporary)
            else:
                try:
                    shutil.copyfile(spooled_path, temporary)
                except (OSError, TypeError) as exc:
                    self._logger.warning("Could not read OctoPrint-spooled BBF: %s", exc)
                    return flask.jsonify(
                        {"error": "OctoPrint could not read the temporary BBF upload"}
                    ), 400
            size = os.path.getsize(temporary)
            if size <= 0 or size > MAX_FIRMWARE_SIZE:
                return flask.jsonify(
                    {"error": "Firmware must be between 1 byte and 32 MiB"}
                ), 413
            try:
                self._validate_firmware_path(temporary)
            except UploadError as exc:
                return flask.jsonify({"error": str(exc)}), 400
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return flask.jsonify({"file": firmware_metadata(destination), "state": self._public_state()})

    def bodysize_hook(self, current_max_body_sizes, *args, **kwargs):
        # OctoPrint prefixes plugin hook routes with /plugin/<identifier>/.
        # Return only the blueprint-relative path or the prefix is duplicated
        # and Tornado rejects larger uploads against its default body limit.
        return [
            ("POST", r"/firmware", 33 * 1024 * 1024),
            ("POST", r"/storage/upload", 1025 * 1024 * 1024),
        ]

    # -- Events and serial receive path -------------------------------------

    def on_event(self, event, payload):
        """Handle core lifecycle plus SpoolManager's documented event names."""
        if (event == "plugin_obico_command"
                or event == getattr(Events, "PLUGIN_OBICO_COMMAND", object())):
            with self._state_lock:
                if self._state.get("supported") and self._state.get("connected"):
                    if self._pause_reason.observe_obico(payload):
                        self._state["pause"] = self._pause_reason.snapshot()
                        self._schedule_publish()
            return
        if event == "FileSelected":
            self._defer(self._warm_startup_analysis, payload or {})
            return
        if event in (Events.PRINT_STARTED, Events.PRINT_PAUSED, Events.PRINT_RESUMED,
                     Events.PRINT_CANCELLING, Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED):
            selected = self._startup_file_info(self._rme_comm)
            job = payload or {}
            if (selected and not selected.get("unresolved") and job.get("origin") and job.get("path")
                    and (job["origin"], job["path"]) != (selected["origin"], selected["path"])):
                self._logger.debug("Ignoring late lifecycle event for prior file: %s %s", event, job.get("path"))
                return
        normalized_event = str(event).lower()
        if normalized_event.startswith("plugin_spoolmanager_"):
            self._defer(self._handle_spoolmanager_event, normalized_event, payload or {})
            return
        if normalized_event.startswith("plugin_spoolman_"):
            self._defer(self._handle_spoolman_event)
            return
        if event == Events.CONNECTED:
            host_compat.install_printer_upload(self._printer, self._native_connector_upload)
            self._retry_file = None
            self._retry_job_path = None
            self._retry_ready = False
            self._complete_firmware_reconnect()
            with self._state_lock:
                self._connection_generation += 1
                connection_generation = self._connection_generation
                recovery_required = bool(
                    self._state["firmware"].get("recovery_required")
                )
            if recovery_required:
                # CONNECTED is emitted only after OctoPrint's line-mode serial
                # handshake succeeds. That acknowledgement is authoritative
                # proof that firmware is no longer consuming raw frames, so a
                # prior unconfirmed writer teardown must not create a permanent
                # disconnect/reconnect loop.
                self._clear_transport_recovery(
                    "OctoPrint line-mode reconnect handshake completed"
                )
                recovery_required = False
            with self._state_lock:
                self._state["connected"] = True
                self._state["running_firmware"] = {}
                self._state["firmware_releases"] = self._empty_state()["firmware_releases"]
                self._running_query_sent = False
                self._release_check_after = 0
                self._state["supported"] = False
                self._state["session"] = {
                    "active": False, "legacy": True, "last_seq": 0,
                    "configuration_revision": 0,
                }
                self._stats_supported = None
                self._stats_probe_sent = False
                self._toolmap_supported = None
                self._toolmap_probe_sent = False
                self._priority_controls_sent.clear()
                self._firmware_completed_controls.clear()
                self._state["stats"] = {"supported": None, "updated": None, "values": {}}
                # Never display a previous printer's tool/loadout as current
                # while capability discovery for this connection is pending.
                self._state["loaded_filaments"] = []
                self._state["manufacturers"] = {"profiles": [], "loaded": []}
                self._state["active_tool"] = self._empty_state()["active_tool"]
                # Connection-local snapshots must never leak across a printer
                # reboot. In particular, an old live chamber value otherwise
                # leaves the navbar bulb lit until discovery eventually runs.
                self._state["light"] = {}
                self._state["tune"] = {}
                self._tune_query_pending = False
                self._tune_poll_after = 0.0
                self._tune_sequence = None
                self._tune_full_after = 0.0
                self._progress_last_command = None
                self._progress_last_sent = 0.0
                self._active_tool_was_single_tool_default = False
                self._pending_tool_park = False
                self._auto_pa_active = False
                # Workflow records are connection-local. Replaying a persisted
                # firmware handoff after reconnect can claim that USB is about
                # to disappear even though no current M997 is running.
                self._state["workflow"] = None
                self._state["prompt"] = None
                self._state["dialog"] = None
                self._state["spooljoin"] = {"supported": None, "entries": []}
                self._suppressed_refresh_transactions.clear()
                self._provider_firmware_signature = None
                self._pending_provider_profile_sync = None
                self._transfer_conflict_cancel = False
                self._preflight_gate_started = False
                self._preflight_file_info = None
                self._toolmap_preflight_decision = None
                self._toolmap_review_completed = False
                self._chamber_job_command = None
            self._publish()
            self._send_command("@RME MACHINE QUERY")
            self._schedule_post_connect_reconciliation(connection_generation, 0)
            self._defer(self._sync_spoolmanager, True)
        elif event in (Events.DISCONNECTING, Events.DISCONNECTED):
            self._firmware_printer_uuid = None
            self._completion_snapshot.reset()
            self._completion_move = None
            self._retry_file = None
            self._retry_job_path = None
            self._retry_ready = False
            if (
                event == Events.DISCONNECTING
                and self._state.get("supported")
                and not self._transport_recovery_required()
                and not self._firmware_reconnect_pending()
            ):
                try:
                    self._send_command("@RME SESSION CLOSE")
                except Exception:
                    pass
            if self._file_service:
                self._file_service.reset("Printer disconnected")
            with self._state_lock:
                self._connection_generation += 1
                self._state["connected"] = False
                self._resume_confirmed_context = None
                self._state["running_firmware"] = {}
                self._state["firmware_releases"] = self._empty_state()["firmware_releases"]
                self._state["supported"] = False
                self._state["session"]["active"] = False
                self._state["storage"].update(
                    supported=False, status="printer disconnected", progress=None,
                    entries=[], native_files=[],
                )
                self._suppressed_refresh_transactions.clear()
                self._provider_firmware_signature = None
                self._pending_provider_profile_sync = None
                self._transfer_conflict_cancel = False
                self._auto_pa_active = False
                self._active_tool_was_single_tool_default = False
                self._pending_tool_park = False
            self._publish()
            if event == Events.DISCONNECTED and self._toolmap_hold_active:
                self._release_toolmap_hold()
            if event == Events.DISCONNECTED:
                with self._state_lock:
                    self._preflight_file_info = None
                    self._preflight_gate_started = False
            if event == Events.DISCONNECTED and self._firmware_reconnect_pending():
                self._begin_firmware_reconnect()
        elif event == Events.PRINT_STARTED:
            token = self._print_start_token(self._rme_comm)
            with self._state_lock:
                if (token is not None and token == self._preflight_start_token
                        and not self._preflight_gate_started):
                    # An already-finished start event must not recreate its gate.
                    return
            with self._state_lock:
                self._pause_reason.reset()
                self._state["pause"] = self._pause_reason.snapshot()
                self._progress_last_command = None
                self._progress_last_sent = 0.0
                job = payload or {}
                self._retry_job_path = (job.get("origin"), job.get("path"))
                self._retry_file = None
                self._retry_ready = False
            if self._printer_transfer_active():
                self._stop_print_started_during_transfer()
                return
            with self._state_lock:
                self._priority_controls_sent.clear()
                self._firmware_completed_controls.clear()
                self._resume_confirmed_context = None
            if token is not None:
                self._prepare_print_start(self._rme_comm)
            self._handle_print_started(payload)
        elif event == Events.PRINT_CANCELLING:
            with self._state_lock:
                self._preflight_cancelled_token = self._print_start_token(self._rme_comm)
                if self._state.get("supported"):
                    self._skip_cancel_script = True
            self._completion_snapshot.reset()
            self._completion_move = None
            # Cancellation preparation is queued as part of the job, so the
            # mapping hold must be released before OctoPrint can process it.
            with self._state_lock:
                if self._preflight_gate_started and not self._print_job_gcode_sent:
                    self._skip_cancel_script = True
            with self._toolmap_prepare_lock:
                self._release_toolmap_hold()
            with self._state_lock:
                transfer_conflict = self._transfer_conflict_cancel
            if transfer_conflict:
                # The transfer interlock uses a direct OctoPrint job hold,
                # separate from the tool-map hold tracked above. Release it so
                # OctoPrint can drain its cancel transition and leave
                # Cancelling instead of wedging the send loop indefinitely.
                self._release_transfer_conflict_hold()
                return
            self._request_priority_control("cancel")
        elif event == Events.PRINT_PAUSED:
            host_state = getattr(self._printer, "get_state_id", lambda: None)()
            if self._state.get("connected") and self._state.get("supported") and host_state is not None and host_state not in ("PAUSING", "PAUSED"):
                return  # A delayed pause-position callback cannot undo a resume.
            with self._state_lock:
                self._state["pause"] = self._pause_reason.pause((payload or {}).get("reason"))
                pause = dict(self._state["pause"])
            self._logger.info("RME print paused: %s (source: %s)", pause["reason"], pause["source"])
            self._schedule_publish()
            # Fallback for pause configurations that do not enqueue a tagged
            # preparation command before transitioning into PAUSED.
            if not self._consume_firmware_completed_control("pause"):
                self._request_priority_control("pause")
        elif event == Events.PRINT_RESUMED:
            host_state = getattr(self._printer, "get_state_id", lambda: None)()
            if self._state.get("connected") and self._state.get("supported") and host_state is not None and host_state not in ("RESUMING", "PRINTING"):
                return
            completed = self._consume_firmware_completed_control("resume")
            with self._state_lock:
                if completed or not (self._state.get("connected") and self._state.get("supported")):
                    self._state["pause"] = self._pause_reason.resume()
            self._schedule_publish()
            if not completed:
                self._request_priority_control("resume")
        elif event in (Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED):
            with self._state_lock:
                self._pause_reason.reset()
                self._state["pause"] = self._pause_reason.snapshot()
            if event != Events.PRINT_DONE:
                self._completion_snapshot.reset()
            self._release_toolmap_hold()
            with self._state_lock:
                selected = self._selected_retry_file()
                self._retry_file = selected if selected and selected[:2] == self._retry_job_path else None
                self._retry_ready = self._retry_file is not None
                self._priority_controls_sent.clear()
                self._firmware_completed_controls.clear()
                self._resume_confirmed_context = None
                self._transfer_conflict_cancel = False
                self._preflight_gate_started = False
                self._preflight_file_info = None
                self._toolmap_preflight_decision = None
                self._toolmap_review_completed = False
                workflow = self._state.get("workflow") or {}
                self._chamber_job_command = None
                if event == Events.PRINT_DONE:
                    machine = self._state.get("machine") or {}
                    if int(machine.get("logical_tools", 0) or 0) > 1:
                        # Successful RME multi-material/toolchanger finalization
                        # leaves the MMU path empty or parks the physical head.
                        # Do not retain the last streamed Tn after that firmware
                        # lifecycle has completed, even if its terminal workflow
                        # event raced OctoPrint's PRINT_DONE event.
                        self._clear_active_tool_locked()
                    if workflow.get("workflow") in (
                        "mmu", "tool_change", "filament_load",
                        "filament_unload", "pressure_advance",
                    ):
                        self._state["workflow"] = None
                if workflow.get("workflow") in EXTRUSION_FAULT_WORKFLOWS:
                    self._state["workflow"] = None
                    if (self._state.get("prompt") or {}).get("kind") == "firmware":
                        self._state["prompt"] = None
                self._auto_pa_active = False
                self._pending_tool_park = False
            self._defer(self._resume_background_queries)

    def gcode_received_hook(self, comm_instance, line, *args, **kwargs):
        if comm_instance is not None:
            self._rme_comm = comm_instance
        """Observe RME records without blocking or bypassing OctoPrint's queue."""
        normalized_line = str(line or "").strip()
        if "FIRMWARE_NAME:" in normalized_line:
            identity = re.search(r"(?:^|\s)UUID:([0-9a-fA-F-]{32,36})(?:\s|$)", normalized_line)
            self._firmware_printer_uuid = identity.group(1).lower() if identity else None
        with self._state_lock:
            if self._state.get("supported") and self._pause_reason.observe(normalized_line):
                self._state["pause"] = self._pause_reason.snapshot()
                self._schedule_publish()
            intentional_pa_abort = bool(
                self._state.get("supported")
                and getattr(self, "_pa_abort_requested", False)
                and normalized_line == "Error:M976 batch tool/MMU change or calibration failed"
            )
            if intentional_pa_abort:
                self._pa_abort_requested = False
        self._observe_pressure_advance_output(normalized_line)
        if intentional_pa_abort:
            self._defer(self._cancel_aborted_pa_print)
            return "echo:M976 calibration canceled by user"
        if re.match(
            r"^\s*//\s*action:\s*notification(?:\s|$)",
            normalized_line,
            re.IGNORECASE,
        ):
            with self._state_lock:
                rme_printer = bool(self._state.get("supported"))
            if (
                rme_printer
                and not self._settings.get_boolean(["legacy_notifications"])
            ):
                message = re.sub(
                    r"^\s*//\s*action:\s*notification\s*",
                    "",
                    normalized_line,
                    flags=re.IGNORECASE,
                ).strip()
                self._accept_legacy_workflow_notification(message)
                # Current RME firmware uses legacy Marlin notifications for
                # some workflow phases (including homing, heater progress and
                # heat soak) even when the structured session lease is not
                # currently active. Once RME support has been discovered,
                # consume the whole notification channel so OctoPrint's
                # action-command notification plugin cannot archive each
                # update. Promotion above keeps the single workflow progress
                # bar current when no structured RME_EVENT accompanies it.
                return None
        if re.match(
            r"^echo:\s*invalid extruder\s+-1\s*$",
            normalized_line,
            re.IGNORECASE,
        ):
            with self._state_lock:
                rme_no_tool_sentinel = bool(
                    self._state.get("supported")
                    and (
                        int(self._state.get("machine", {}).get("single_nozzle", 0))
                        or int(self._state.get("machine", {}).get("logical_tools", 0)) > 1
                    )
                )
            if rme_no_tool_sentinel:
                # Buddy uses -1 as the sentinel for "no tool selected" when
                # an unload/cleanup command runs with the MMU path empty or
                # all INDX/XL tools parked (including M104 S0 and M107).
                # OctoPrint interprets the generic Marlin diagnostic as a
                # rejected T0 and permanently suppresses later T0 commands.
                # It is not a rejected tool-selection command, so consume only
                # this exact RME sentinel while leaving real Tn errors visible.
                return None
        if (
            normalized_line.lower() == "start"
            and self._transport_recovery_required()
        ):
            self._clear_transport_recovery("printer startup banner observed")
            self._defer(self._send_command, "@RME MACHINE QUERY")
        record = parse_line(line)
        if record and record.get("record") in ("event", "prompt"):
            with self._state_lock:
                if self._state.get("supported"):
                    text = str(record.get("message") or record.get("code") or "")
                    fault = (record.get("type") == "error" or record.get("state") in ("paused", "failed")
                             or record.get("state") == "waiting" and record.get("workflow") in
                             EXTRUSION_FAULT_WORKFLOWS.union(("wastebin", "waste_bin", "mmu")))
                    if fault and self._pause_reason.evidence(text, "Firmware workflow"):
                        self._state["pause"] = self._pause_reason.snapshot()
                        self._schedule_publish()
        if self._uploader:
            self._uploader.handle_response(line, record)
        if self._file_service:
            self._file_service.handle_response(record)
        if record:
            self._handle_record(record)
            # M998 reports transaction failures with Marlin's Error prefix, but
            # they are recoverable transfer failures rather than printer safety
            # faults. The uploader has consumed the record; keep OctoPrint from
            # treating this one namespaced error as a fatal firmware condition.
            if record.get("record") == "upload_error" and line.strip().startswith("Error:"):
                return "echo:" + line.strip()[len("Error:") :].lstrip()
        return line

    def _accept_legacy_workflow_notification(self, message):
        """Promote a legacy firmware notice into transient workflow state.

        A few current Buddy paths emit only ``//action:notification`` even
        though an RME session requested structured events. Consuming those
        lines without first promoting them would remove the only progress
        signal available to the browser.
        """
        message = str(message or "").strip()
        if not message:
            return
        progress_match = re.search(r"(?:^|\s)(\d{1,3})%\s*$", message)
        progress = None
        if progress_match:
            progress = max(0, min(100, int(progress_match.group(1))))
        now = int(time.time())
        candidate = {"workflow": "printer", "message": message}
        workflow = classify_workflow(candidate)
        with self._state_lock:
            previous = self._state.get("workflow") or {}
            if (
                previous.get("seq") is not None
                and not previous.get("legacy_expires_at")
                and now - int(previous.get("received_at", 0)) <= 5
            ):
                # A current structured RME_EVENT carries more state than its
                # legacy notification mirror and remains authoritative.
                return
            pressure_advance_phase = bool(
                self._auto_pa_active
                and workflow in PRESSURE_ADVANCE_PHASE_WORKFLOWS
            )
            if pressure_advance_phase:
                workflow = "pressure_advance"
            phase_started = (
                previous.get("phase_started_at", now)
                if previous.get("workflow") == workflow else now
            )
            promoted = {
                "record": "event",
                "type": "progress" if progress is not None else "status",
                "workflow": workflow,
                "state": "active",
                "message": message,
                "received_at": now,
                "phase_started_at": phase_started,
            }
            if not pressure_advance_phase:
                # Do not let a one-shot Homing/status notice remain forever.
                # Repeated heater percentages renew this short lease. M976's
                # synthetic parent instead lives until its batch terminal line.
                promoted["legacy_expires_at"] = now + 15
            if progress is not None:
                promoted["progress"] = progress
            self._state["workflow"] = promoted
        self._schedule_publish()

    def action_command_hook(self, comm_instance, line, action, *args, **kwargs):
        """Remember firmware-completed pause states to avoid echoing them back.

        Buddy reports both requests (``pause``/``resume``) and completed state
        (``paused``/``resumed``). Only requests need a service command from the
        host; completion events merely synchronize OctoPrint's state.
        """
        name = str(kwargs.get("name") or action or "").strip().lower()
        if name == "rme_retry":
            # Emitted only after the printer's bed-clear confirmation. Keep
            # receive callbacks nonblocking and coalesce repeated presses.
            with self._state_lock:
                if not self._state.get("supported") or self._retry_running:
                    return
                self._retry_running = True
                generation = self._connection_generation
                file_identity = self._retry_file
            self._defer(self._restart_confirmed_print, generation, file_identity)
            return
        with self._state_lock:
            if not (self._state.get("connected") and self._state.get("supported")):
                return
        completed = {"paused": "pause", "resumed": "resume"}.get(name)
        if name in ("pause", "resume", "paused", "resumed"):
            with self._state_lock:
                self._control_revision += 1
                direction = "pause" if name in ("pause", "paused") else "resume"
                opposite = "resume" if direction == "pause" else "pause"
                if name in ("pause", "resume"):
                    self._firmware_control_boundaries[direction] = self._control_revision
                boundary = self._firmware_control_boundaries[direction] or self._control_revision
                if self._priority_control_revisions.get(opposite, 0) <= boundary:
                    self._priority_controls_sent.discard(opposite)
                    self._priority_control_revisions.pop(opposite, None)
                self._firmware_completed_controls.discard(opposite)
        if completed:
            with self._state_lock:
                if self._state.get("supported"):
                    self._firmware_completed_controls.add(completed)
            if completed == "resume":
                self._confirmed_firmware_resume(comm_instance or self._rme_comm)

    def _selected_retry_file(self):
        try:
            file_info = (self._printer.get_current_data().get("job") or {}).get("file") or {}
        except (AttributeError, TypeError):
            return None
        if file_info.get("origin") != "local" or not file_info.get("path"):
            return None
        return tuple(file_info.get(key) for key in ("origin", "path", "size", "date"))

    def _restart_confirmed_print(self, generation, file_identity):
        """Restart the same completed streamed job, never resume/reselect one."""
        try:
            with self._state_lock:
                if (generation != self._connection_generation
                        or not self._state.get("connected")
                        or not self._state.get("supported")
                        or not self._retry_ready or file_identity is None
                        or file_identity != self._retry_file):
                    raise ValueError("No completed RME job is available to retry")
                if self._state.get("lock", {}).get("locked"):
                    raise ValueError("Unlock the printer before retrying")
            if self._printer_transfer_active() or self._print_job_active():
                raise ValueError("Wait until the printer and OctoPrint are idle")
            if not self._printer.is_operational():
                raise ValueError("Printer is not operational")
            if self._selected_retry_file() != file_identity:
                raise ValueError("Selected file changed; restart from OctoPrint")
            with self._state_lock:
                if generation != self._connection_generation or self._retry_file != file_identity:
                    raise ValueError("Retry expired")
                self._retry_ready = False
            # Use OctoPrint's normal start path: mapping/preflight and all
            # normal start G-code run again. Never resume an aborted stream.
            self._printer.start_print()
            self._retry_notice("Restart requested", False)
        except Exception as exc:
            if generation == self._connection_generation:
                self._retry_notice(str(exc), True)
        finally:
            with self._state_lock:
                self._retry_running = False

    def _retry_notice(self, message, error):
        if hasattr(self, "_plugin_manager"):
            self._plugin_manager.send_plugin_message(self._identifier, {
                "retry_notice": {"message": message, "error": error},
            })
        if error:
            self._logger.warning("RME reprint refused: %s", message)
            if self._state.get("connected"):
                self._send_command("M117 RME retry unavailable - check OctoPrint")

    def atcommand_sending_hook(
        self, comm_instance, phase, command, parameters, *args, **kwargs
    ):
        """Forward OctoPrint's reserved ``@RME`` host command to firmware.

        OctoPrint consumes all at-commands locally and normally skips their
        serial write. Registering this sending-phase hook is therefore required
        for discovery itself as well as every later RME session command. The
        command still travels through OctoPrint's single serialized writer; no
        competing serial descriptor is opened.
        """
        if phase != "sending" or str(command).upper() != "RME":
            return
        parameters = str(parameters or "").strip()
        tags = set(kwargs.get("tags") or ())
        if parameters.upper() == "SNAPSHOT":
            # Host-only barrier, never forward to firmware. Place after M400
            # and before the final bed-lowering move in sliced end G-code.
            finishing = getattr(self._printer, "get_state_id", lambda: None)() == "FINISHING"
            if (self._state.get("supported") and (self._printer.is_printing() or finishing)
                    and {"source:file", "source:job"}.intersection(tags)):
                try:
                    self._completion_snapshot.capture(self._plugin_manager, self._printer, self._logger)
                except Exception:
                    self._logger.warning("RME completion snapshot unavailable; continuing end G-code", exc_info=True)
            return
        plugin_origin = "plugin:rme_compatibility" in tags
        operator_origin = not plugin_origin and bool(
            {"source:terminal", "source:api"}.intersection(tags)
        )
        if self._transport_recovery_required():
            self._logger.warning(
                "Blocked @RME %s while printer reboot recovery is required",
                parameters,
            )
            return
        # Terminal commands use the same serialized writer as plugin traffic,
        # but a line/binary FILE transaction is an exclusive protocol session.
        # Let its plugin-tagged frames continue while refusing an operator/API
        # command that could otherwise be inserted between acknowledged chunks.
        if operator_origin and bool(
            (self._uploader and self._uploader.busy)
            or (self._file_service and self._file_service.busy)
        ):
            self._logger.warning(
                "Blocked terminal @RME %s while an RME transfer is active",
                parameters,
            )
            return
        raw_match = re.match(r"^FILE RAW_SESSION token=([0-9a-f]{32})$", parameters)
        if raw_match:
            token = raw_match.group(1)
            with self._binary_frame_lock:
                session = self._binary_session
            if session is None or session["token"] != token:
                self._logger.error("RME binary session marker expired before transmission")
                return
            try:
                serial_port = getattr(comm_instance, "_serial", None)
                if serial_port is None or not callable(getattr(serial_port, "write", None)):
                    raise RuntimeError("OctoPrint raw serial transport is unavailable")
                while True:
                    # Hold OctoPrint's writer until COMPLETE/ABORTED queues the
                    # sentinel. Releasing it on a timeout lets ordinary line
                    # traffic corrupt firmware's active raw-frame decoder.
                    pending = session["queue"].get()
                    if pending is None:
                        return
                    frame = pending["frame"]
                    try:
                        written = 0
                        while written < len(frame):
                            count = serial_port.write(frame[written:])
                            if count is None:
                                written = len(frame)
                                continue
                            count = int(count)
                            if count <= 0:
                                raise RuntimeError(
                                    "OctoPrint raw serial transport made no progress"
                                )
                            written += count
                        # Drain each complete frame to the CDC endpoint. Current
                        # Buddy bounds and snapshots its parser, so no host-side
                        # delay is needed between its negotiated window frames.
                        flush = getattr(serial_port, "flush", None)
                        if callable(flush):
                            flush()
                    except Exception as exc:
                        pending["error"] = exc
                    finally:
                        pending["event"].set()
                    # Zero-payload frames only request finalize/abort. Keep the
                    # writer reserved until the matching receive record causes
                    # the file service to release this session explicitly.
            except Exception as exc:
                self._logger.error("RME binary send session failed: %s", exc)
            finally:
                with self._binary_frame_lock:
                    if self._binary_session is session:
                        self._binary_session = None
                done = session.get("done")
                if done is not None:
                    done.set()
            return
        if "\r" in parameters or "\n" in parameters:
            self._logger.warning("Refusing multiline @RME command")
            return
        full_command = "@RME" + ((" " + parameters) if parameters else "")
        do_send = getattr(comm_instance, "_do_send", None)
        if not callable(do_send):
            self._logger.error(
                "OctoPrint does not expose its serialized send primitive; "
                "%s was not transmitted", full_command
            )
            return
        do_send(full_command, gcode=None)

    def _begin_binary_transport(self):
        """Reserve OctoPrint's writer thread until raw mode is finalized."""
        token = uuid.uuid4().hex
        with self._binary_frame_lock:
            if self._binary_session is not None:
                raise FileServiceError("A raw printer transfer is already active")
            self._binary_session = {
                "token": token,
                "queue": queue.Queue(),
                "done": threading.Event(),
            }
        return "@RME FILE RAW_SESSION token=%s" % token

    def _send_binary_frame(self, frame):
        """Pass one raw frame to the reserved OctoPrint writer thread."""
        pending = {
            "frame": bytes(frame), "event": threading.Event(), "error": None,
        }
        with self._binary_frame_lock:
            session = self._binary_session
        if session is None:
            raise FileServiceError("Raw printer transport is not active")
        session["queue"].put(pending)
        if not pending["event"].wait(20):
            raise FileServiceError("Timed out writing raw printer data")
        if pending["error"]:
            raise FileServiceError(
                "Could not write raw printer data: %s" % pending["error"]
            )

    def _end_binary_transport(self):
        """Release an armed raw writer when binary negotiation fails."""
        with self._binary_frame_lock:
            session = self._binary_session
        if session is not None:
            session["queue"].put(None)
            done = session.get("done")
            if done is not None and not done.wait(10):
                raise FileServiceError(
                    "Timed out releasing OctoPrint's raw serial writer"
                )

    def _consume_firmware_completed_control(self, action):
        with self._state_lock:
            if action not in self._firmware_completed_controls:
                return False
            self._firmware_completed_controls.discard(action)
            return True

    def gcode_script_hook(self, comm_instance, script_type, script_name, *args, **kwargs):
        """Acquire the mapping hold at OctoPrint's synchronous start boundary.

        ``PrintStarted`` is dispatched asynchronously and can race the serial
        send loop. ``beforePrintStarted`` is rendered synchronously before that
        loop starts, including when another plugin calls ``start_print``.
        """
        if script_type == "gcode" and script_name == "beforePrintStarted":
            self._prepare_print_start(comm_instance)
        elif script_type == "gcode" and script_name == "afterPrintCancelled":
            with self._state_lock:
                if self._state.get("supported") or (self._preflight_gate_started and not self._print_job_gcode_sent):
                    self._skip_cancel_script = True
        return None

    def _print_start_token(self, comm_instance):
        """Identify a start, including consecutive starts of the same file."""
        current = getattr(comm_instance, "_currentFile", None)
        try:
            started = current.getStartTime()
            if not isinstance(started, (int, float)) or not 0 < started < float("inf"):
                return None
            return (self._connection_generation, current.getFileLocation(),
                    current.getFilename(), started)
        except (AttributeError, TypeError, ValueError):
            return None

    def _prepare_print_start(self, comm_instance):
        # OctoPrint emits PrintStarted BEFORE running beforePrintStarted. Either
        # callback may arrive first; approval between them must not open a new
        # review. A filename alone cannot identify repeated prints safely.
        with self._toolmap_prepare_lock:
            token = self._print_start_token(comm_instance)
            if token is not None and token == self._preflight_cancelled_token:
                return False
            if token is not None and token == self._preflight_start_token:
                return self._preflight_start_ready
            self._completion_snapshot.reset()
            if self._printer_transfer_active():
                self._stop_print_started_during_transfer()
                return
            with self._state_lock:
                self._preflight_start_token = token
                self._preflight_start_ready = False
                self._preflight_file_info = self._startup_file_info(comm_instance)
                self._preflight_gate_started = True
                self._toolmap_review_completed = False
                self._toolmap_preflight_decision = None
                self._print_job_gcode_sent = False
                self._skip_cancel_script = False
                self._state['tool_changes'] = {}
            # Queue explicit family repair BEFORE the review or any job G-code.
            # This also repairs per-tool ad-hoc copies, not just menu presets.
            repairs = self._loaded_material_repair_commands()
            if repairs:
                self._send_commands(repairs + ["M865 Q"])
            self._prepare_toolmap_prompt(record_preflight=True)
            self._prepare_mesh_area()
            self._prepare_chamber_job()
            self._prepare_completion_move()
            with self._state_lock:
                needs_review = (self._state.get("supported")
                    and self._toolmap_preflight_decision is not False
                    and (self._state.get("session", {}).get("preflight") == 1 or (
                        int(self._state.get("machine", {}).get("logical_tools", 0)) > 1
                        and (self._settings.get_boolean(["prompt_toolmap_on_print"])
                             or self._state.get("spooljoin", {}).get("supported") is True))))
                if needs_review and not (self._toolmap_hold_active or self._toolmap_review_completed):
                    raise RuntimeError("Required RME mapping review was not held")
                self._preflight_start_ready = True
            return True

    def gcode_queuing_hook(self, comm_instance, phase, cmd, cmd_type, gcode,
                           subcode=None, tags=None, *args, **kwargs):
        """Handle the preflight cancel macro and RME out-of-band controls.

        OctoPrint tags its pause/resume/cancel preparation commands. Detecting
        those tags at the queue boundary lets the matching RME command jump
        the host queue before a blocking heater, probe, or MMU command returns.
        Explicit M601/M602/M604 commands are rerouted the same way.
        """
        tags = tags or kwargs.get("tags") or set()
        if (phase == "queuing" and str(gcode or "").upper() == "M110"
                and "trigger:comm.start_print" in tags):
            # Continuous Print can suppress sendGcodeScript entirely, skipping
            # every beforePrintStarted hook. This reset is taken from the job
            # queue before any file line, so acquire the same per-start gate
            # here as well. Never gate unrelated/reconnect/resend M110s.
            self._gate_print_start_boundary(comm_instance)
            # Do not prepend M75/chamber job metadata to this reset: that would
            # enter serial printing and cancel the still-active native review.
            return None
        with self._state_lock:
            skip = self._skip_cancel_script and "script:afterPrintCancelled" in tags
            supported = self._state.get("supported", False)
        if skip:
            return (None,)
        if not supported:
            return None
        if (phase == "queuing" and str(gcode or "").upper() in ("M117", "M73")
                and not {"source:file", "source:job", "source:api", "source:terminal", "rme:priority_control"}.intersection(tags)
                and getattr(getattr(self, "_printer", None), "get_state_id", lambda: None)() == "RESUMING"):
            # Periodic host display/ETA updates must not starve the resume
            # marker. File G-code, manual commands and recovery controls stay
            # intact; the next ordinary progress refresh updates the display.
            return (None,)
        if (phase == "queuing" and str(gcode or "").upper() == "M73"
                and not {"source:file", "source:job"}.intersection(tags)):
            # Detailed-progress callbacks can run before the synchronous
            # review gate. Buddy treats M73 P0 R... as a print-start marker,
            # so host telemetry here can make REVIEW BEGIN fail printer_busy.
            # Keep real file commands and all established-print updates intact.
            host_starting = getattr(self._printer, "get_state_id", lambda: None)() == "STARTING"
            with self._state_lock:
                review_waiting = self._toolmap_hold_active
            if host_starting or review_waiting:
                return (None,)
        implementation = self._cancel_object_implementation()
        if implementation is not None:
            object_safety.prepare_queue(implementation)
        if phase == "queuing" and {"source:job", "source:file"}.intersection(tags):
            with self._state_lock:
                chamber_job = self._chamber_job_command
                self._chamber_job_command = None
            if chamber_job:
                # Job metadata must follow the serial lifecycle reset, in FIFO,
                # before any sliced motion/heating can enable chamber cooling.
                prefix = [] if str(gcode or "").upper() == "M75" else [("M75", None)]
                if not prefix:
                    return [(cmd, cmd_type), (chamber_job, None)]
                return prefix + [(chamber_job, None), (cmd, cmd_type)]
        if {"script:afterPrintPaused", "script:beforePrintResumed"}.intersection(tags):
            # RME owns retract/park/reheat/unpark. Host macros must not move
            # an empty toolhead or race restoration of the firmware resume pose.
            if "script:beforePrintResumed" in tags:
                # Core can stop queue advancement after discarding a macro,
                # including after a real command ACK or foreign hold release.
                # Only confirmed physical resume permits this deferred kick.
                self._schedule_confirmed_resume_advance(comm_instance)
            return (None,)
        if (phase == "queuing" and {"source:api", "source:terminal"}.intersection(tags)
                and not {"source:file", "source:job", "rme:priority_control"}.intersection(tags)):
            with self._state_lock:
                live = live_control_command(cmd, self._state)
            if live:
                self._send_priority_services([live], "control")
                return (None,)
        # Only explicit operator/API chamber changes bypass a heater wait.
        # File G-code stays FIFO; older firmware keeps the normal M141 path.
        if (phase == "queuing" and {"source:api", "source:terminal"}.intersection(tags)
                and not {"source:file", "source:job"}.intersection(tags)
                and self._state.get("machine", {}).get("live_chamber") == 1
                and self._state.get("session", {}).get("active")):
            chamber_target = re.fullmatch(r"\s*M141\s+S(\d{1,3})(?:\.0+)?\s*(?:;[^\r\n]*)?", str(cmd or ""), re.I)
            if chamber_target and int(chamber_target.group(1)) <= 255:
                self._send_priority_services(
                    ["@RME TEMPERATURE SET chamber=%d" % int(chamber_target.group(1))],
                    "temperature",
                )
                return (None,)
        if phase == "queuing" and "source:file" in tags:
            with self._state_lock:
                target = self._completion_move
                if (target and "filepos:%d" % target[0] in tags
                        and normalize_end_move(cmd) == target[1]):
                    self._completion_move = None
                    return [("M400", None, set(tags)), ("@RME SNAPSHOT", None, set(tags)), (cmd, cmd_type, set(tags))]
        if (phase == "queuing" and {"source:job", "source:file"}.intersection(tags)
                and is_adaptive_probe(cmd)):
            with self._state_lock:
                area_command = self._mesh_area_command
                mesh_supported = self._state.get("machine", {}).get("mesh_area") == 1
            if area_command and mesh_supported:
                return [(area_command, None, {"plugin:rme_compatibility"}), (cmd, cmd_type)]
        if "rme:priority_control" in tags:
            revisions = [tag.split(":")[-1] for tag in tags if tag.startswith("rme:control_revision:")]
            if revisions:
                control_action = {"M601": "pause", "M602": "resume", "M604": "cancel"}.get(str(gcode or "").upper())
                with self._state_lock:
                    if control_action not in self._priority_controls_sent or revisions != [str(self._priority_control_revisions.get(control_action))]:
                        return (None,)  # A newer physical/operator transition superseded this send.
            # Recheck at the queue boundary: startup may have begun since the
            # periodic worker sampled state. Never precede OctoPrint's M110.
            if "trigger:rme.progress" in tags and not self._host_progress_ready():
                with self._state_lock:
                    self._progress_pending_until = 0.0
                return (None,)
            return self._force_send_rme_control(comm_instance, cmd, gcode)

        # Some progress/display plugins mirror this Marlin status onto the
        # printer with M117.  Buddy already owns its on-printer motor-state UI,
        # and this informational text otherwise obscures the useful printer
        # status.  Keep every other M117 untouched.
        if re.match(
            r"^\s*M117\s+motors\s+enabled\.?\s*$",
            str(cmd or ""),
            re.IGNORECASE,
        ):
            return (None,)

        # OctoPrint has no public hook for replacing its SD file-list backend.
        # Suppress only the native refresh command after positive RME FILE
        # discovery, then repopulate the Files view through the plugin state.
        if str(gcode or "").upper().startswith("M20"):
            with self._state_lock:
                use_rme_files = bool(self._state["storage"].get("supported"))
            if use_rme_files:
                if not self._print_job_active():
                    self._defer(self._refresh_native_storage_files)
                return (None,)

        tagged_action = next((
            action for action in ("cancel", "pause", "resume")
            if "trigger:" + action in tags
        ), None)
        command_actions = {"M601": "pause", "M602": "resume", "M604": "cancel"}
        command_action = command_actions.get(str(gcode or "").upper())
        action = command_action or tagged_action
        if action:
            host_state = getattr(self._printer, "get_state_id", lambda: None)()
            stale_tag = tagged_action in ("pause", "resume") and host_state is not None and host_state not in (
                ("PAUSING", "PAUSED") if tagged_action == "pause" else ("RESUMING", "PRINTING"))
            with self._state_lock:
                completed_tag = tagged_action in self._firmware_completed_controls
            if not stale_tag and not completed_tag:
                self._request_priority_control(action)
        # An explicit service command is resent with force=True below; leaving
        # its original copy queued would execute the action twice later.
        return (None,) if command_action else None

    def _gate_print_start_boundary(self, comm_instance):
        token = self._print_start_token(comm_instance)
        with self._state_lock:
            if (token is not None and token == self._preflight_start_token
                    and self._preflight_start_ready):
                return
            # This hook owns the sending lock. Acquire a counted hold now, but
            # never wait here for a worker that might be trying to send.
            ticket = object()
            if not comm_instance.set_job_on_hold(True, blocking=True):
                raise RuntimeError("Could not hold startup for RME mapping review")
            self._startup_boundary_holds[ticket] = comm_instance

        def prepare():
            try:
                if token != self._print_start_token(comm_instance):
                    return  # Retain hold until cancellation cleanup.
                if not self._prepare_print_start(comm_instance):
                    return
            except Exception:
                self._logger.exception("RME startup review failed; keeping startup held")
                self._printer.cancel_print()
                return  # Never release on failure before cancellation is handled.
            # Preparation explicitly verified that any required review owns
            # its own hold (or was already approved). Only now transfer the
            # temporary hold. A cancellation may already have cleaned it up.
            with self._state_lock:
                owner = self._startup_boundary_holds.pop(ticket, None)
            if owner is not None:
                owner.set_job_on_hold(False)

        self._defer(prepare)

    def gcode_sent_hook(self, comm_instance, phase, cmd, cmd_type, gcode,
                        subcode=None, tags=None, *args, **kwargs):
        """Record job transmission and the latest tool selected by G-code.

        Buddy's M865 query reports filament metadata but not the currently
        selected tool. Tracking an actually transmitted ``Tn`` command is the
        same source OctoPrint uses for streamed MMU/toolchanger jobs and avoids
        claiming that a merely queued command is already active.
        """
        tags = tags or kwargs.get("tags") or set()
        is_job_command = "source:job" in tags or "source:file" in tags
        is_cancel_command = "trigger:cancel" in tags or "trigger:comm.cancel" in tags
        if is_job_command and not is_cancel_command:
            with self._state_lock:
                self._print_job_gcode_sent = True
        tool_match = re.match(r"^\s*T(-?\d+)(?:\s|$)", str(cmd or ""), re.IGNORECASE)
        park_match = re.match(r"^\s*P0(?:\s|$)", str(cmd or ""), re.IGNORECASE)
        with self._state_lock:
            supported = self._state.get("supported", False)
            machine = self._state.get("machine") or {}
            toolchanger = bool(
                int(machine.get("logical_tools", 0) or 0) > 1
                and not int(machine.get("single_nozzle", 0) or 0)
            )
            if supported and park_match and toolchanger:
                self._pending_tool_park = True
        if supported and tool_match:
            logical_tool = int(tool_match.group(1))
            with self._state_lock:
                self._pending_tool_park = False
                capacity = int(
                    (self._state.get("machine") or {}).get("tool_capacity", 0) or 0
                )
                no_tool = logical_tool < 0 or bool(capacity and logical_tool >= capacity)
                if no_tool:
                    self._clear_active_tool_locked()
            if no_tool:
                self._schedule_publish()
            else:
                self._set_active_tool(logical_tool)
        if (supported and re.match(r"^\s*M976(?:\s|$)", str(cmd or ""), re.IGNORECASE)
                and not re.search(r"(?:^|\s)(?:W(?:\d|\s|$)|I(?=\s|$))", str(cmd or "").split(";", 1)[0], re.IGNORECASE)):
            self._start_pressure_advance_workflow(batch=bool(re.search(
                r"(?:^|\s)[AK](?:\s|\d|$)", str(cmd).split(";", 1)[0], re.IGNORECASE
            )))
        if supported and (tool_match or park_match):
            # Events can be disabled or the lease absent. Ask for the live
            # selection even when no workflow close event will arrive.
            self._defer(self._send_command, "@RME SESSION QUERY")

    def _handle_record(self, record):
        """Fold one parsed firmware record into the authoritative UI state."""
        kind = record["record"]
        if kind == "startup_ack":
            with self._state_lock:
                if self._startup_request == (record.get("id"), record.get("action")):
                    self._startup_reply = bool(record.get("accepted"))
                    self._startup_reply_ready.set()
            return
        if kind in ("review", "preflight", "preflight_error"):
            with self._state_lock:
                self._toolmap_review_records.put(dict(record))
                start_worker = not self._toolmap_review_worker
                self._toolmap_review_worker = True
            if start_worker:
                self._defer(self._drain_tool_review_records)
            return
        if kind == "firmware_running":
            with self._state_lock:
                if self._state.get("connected") and self._state.get("supported"):
                    self._state["running_firmware"] = dict(record)
                    self._release_check_after = 0
            self._schedule_publish()
            return
        if kind.startswith("upload_") or kind.startswith("file_"):
            return
        if kind == "machine":
            record = self._normalize_machine_topology(record)
        follow_up = []
        apply_profile = False
        pause_reconcile_revision = None
        with self._state_lock:
            if kind == "machine":
                self._state["supported"] = True
                # MACHINE is a capability snapshot, not a delta. Absence means
                # unsupported, including after a downgrade/reflash in-place.
                # Preserve separately reported envelope/limits in this mapping.
                self._state['machine'].update(live_controls=0, live_chamber=0, live_dock_fan=0)
                self._state["machine"].update(record)
                if (
                    int(record.get("logical_tools", 0) or 0) > 1
                    and self._active_tool_was_single_tool_default
                ):
                    self._clear_active_tool_locked()
                # Build the provider alias table before M865 Q so printer-side
                # selections can be resolved without first overwriting them.
                follow_up.append("initialize_spool_sync")
                follow_up.append("initialize_storage")
                follow_up.append("probe_stats")
                # The initial RME_LIGHT record plus its RME_LIGHT_LIVE tail is
                # authoritative for the navbar indicator on this connection.
                follow_up.append("@RME LIGHT QUERY")
                if (
                    int(record.get("logical_tools", 0)) == 1
                    and self._state["active_tool"].get("logical") is None
                    and "active_tool" not in self._state["session"]
                ):
                    self._state["active_tool"]["logical"] = 0
                    self._active_tool_was_single_tool_default = True
                    self._refresh_active_tool_locked()
                if self._settings.get_boolean(["auto_open_session"]):
                    follow_up.append("open_session")
            elif kind in ("envelope", "limits"):
                self._state["machine"].update(record)
                if kind == "limits":
                    apply_profile = self._settings.get_boolean(["auto_machine_profile"])
                    if (
                        self._toolmap_supported is not False
                        and not self._toolmap_probe_sent
                    ):
                        self._toolmap_probe_sent = True
                        follow_up.append("@RME TOOLMAP QUERY")
            elif kind == "session":
                self._state["session"]["wastebin"] = int(record.get("wastebin", 0))
                self._state["session"]["preflight"] = int(record.get("preflight", 0))
                self._state["session"]["tool_review"] = int(record.get("tool_review", 0))
                self._state["session"]["material_repair"] = int(record.get("material_repair", 0))
                if record.get("preferred_baud"):
                    self._defer(self._configure_auto_baud)
                previous_lease = bool(self._state["session"].get("active"))
                self._state["session"].update({
                    key: value for key, value in record.items() if key != "record"
                })
                # Build 8 renamed this field to distinguish the RME lease from
                # actual printer activity. Older firmware remains supported.
                lease = record.get("lease", record.get("active"))
                self._state["session"]["active"] = bool(lease)
                self._state["session"]["legacy"] = bool(record.get("legacy"))
                # New firmware snapshots the live selection on OPEN, QUERY,
                # and KEEPALIVE, including LCD-initiated parking. Missing fields
                # on older builds must not erase our transmitted-tool fallback.
                if "active_tool" in record:
                    reported_tool = str(record["active_tool"]).strip().lower()
                    if reported_tool == "none":
                        self._clear_active_tool_locked()
                    elif re.fullmatch(r"\d+", reported_tool):
                        tool = int(reported_tool)
                        capacity = int(self._state["machine"].get("tool_capacity", 0) or 0)
                        if not capacity or tool < capacity:
                            self._set_active_tool_locked(tool)
                # A fresh session record is authoritative printer state. If
                # the printer remains connected and IDLE after a claimed
                # firmware handoff, no bootloader restart is in progress.
                # Clear that stale handoff before it can cancel a new print.
                printer_state = str(record.get("printer_state", "")).upper()
                if lease and "pause_phase" in record:
                    pause_reconcile_revision = self._control_revision
                    follow_up.append("reconcile_printer_pause")
                firmware_status = self._state["firmware"].get("status")
                workflow = self._state.get("workflow") or {}
                if (
                    printer_state == "IDLE"
                    and not int(
                        self._state.get("storage", {}).get("caps", {}).get(
                            "firmware_status", 0
                        )
                    )
                    and (
                        firmware_status in ("flashing", "restarting")
                        or (
                            firmware_status == "flash_queued"
                            and self._firmware_handoff_started_at
                            and time.monotonic() - self._firmware_handoff_started_at >= 5
                        )
                    )
                    and not self._state["firmware"].get("recovery_required")
                ):
                    self._state["firmware"] = self._empty_state()["firmware"]
                    if workflow.get("workflow") == "firmware_update":
                        self._state["workflow"] = None
                    self._transfer_conflict_cancel = False
                    self._firmware_handoff_started_at = 0
                    follow_up.append("release_transfer_conflict")
                # KEEPALIVE returns the same session record every ten seconds.
                # Only the inactive -> active transition needs the discovery
                # snapshot; treating every acknowledgement as a new session
                # creates an endless full configuration poll loop.
                if lease and not previous_lease:
                    follow_up.append("@RME DIALOG QUERY")
                    follow_up.append("refresh_configuration:all")
                    follow_up.append("reconcile_firmware_stage")
                elif (
                    lease and printer_state == "IDLE"
                    and firmware_status in ("ready", "staged", "reconnected")
                    and time.monotonic() - getattr(self, "_last_firmware_stage_check", 0) >= 30
                ):
                    # Boot cleanup may finish after the initial reconnect
                    # snapshot. Refresh truth; never infer deletion from the
                    # installed version or merely hide a surviving candidate.
                    self._last_firmware_stage_check = time.monotonic()
                    follow_up.append("reconcile_firmware_stage")
            elif kind == "event":
                now = int(time.time())
                record["workflow"] = classify_workflow(record)
                if record["workflow"] == "indx_tool_offset_calibration":
                    # Current 6.9.0 emits wizard/G427 phases in the state field.
                    # Preserve the phase while normalizing the UI lifecycle.
                    phase = str(record.get("state", ""))
                    if phase in (
                        "intro", "ensure_nozzles_clean", "clean_nozzles_cold",
                        "clean_nozzles_hot", "moving_away", "homing",
                        "picking_tool", "calibrating", "success", "failed",
                    ):
                        record["phase"] = phase
                        record["state"] = (
                            "complete" if phase == "success" else
                            "waiting" if phase == "failed" else "active"
                        )
                        if phase == "failed":
                            record["message"] = ("Tool offset calibration failed; calibration has not passed. "
                                                 "Choose from the recovery actions reported by the printer.")
                        if phase in ("intro", "ensure_nozzles_clean", "clean_nozzles_cold", "clean_nozzles_hot"):
                            follow_up.append("query_dialog_priority")
                previous_workflow = self._state.get("workflow") or {}
                original_workflow = record.get("workflow")
                selected_tool = self._workflow_tool(record)
                reports_no_tool = self._workflow_reports_no_tool(record)
                event_state = str(record.get("state", "")).lower()
                event_failed = bool(
                    record.get("type") == "error"
                    or event_state in ("canceled", "cancelled", "failed", "stopped")
                )
                if (
                    original_workflow in ("tool_change", "indx_tool_change", "filament_load", "filament_unload", "mmu")
                    and (workflow_is_terminal(record) or event_failed)
                    and "active_tool" in self._state["session"]
                ):
                    follow_up.append("@RME SESSION QUERY")
                capacity = int(
                    (self._state.get("machine") or {}).get("tool_capacity", 0) or 0
                )
                if original_workflow in ("tool_change", "indx_tool_change") and (
                    reports_no_tool
                    or selected_tool is not None
                    and capacity
                    and selected_tool >= capacity
                ):
                    self._clear_active_tool_locked()
                    self._pending_tool_park = False
                elif (
                    original_workflow in ("tool_change", "indx_tool_change")
                    and self._pending_tool_park
                    and (workflow_is_terminal(record) or event_failed)
                ):
                    # P0 parks XL/INDX tools, but current terminal events carry
                    # no target. Clear only after success; a failed park leaves
                    # the previously selected tool authoritative.
                    if not event_failed:
                        self._clear_active_tool_locked()
                    self._pending_tool_park = False
                elif (
                    selected_tool is not None
                    and original_workflow in ("tool_change", "indx_tool_change", "filament_load", "mmu")
                    and record.get("type") != "error"
                    and str(record.get("state", "")).lower()
                    not in ("canceled", "cancelled", "failed", "stopped")
                ):
                    self._pending_tool_park = False
                    self._set_active_tool_locked(selected_tool)
                # A completed shared-nozzle unload is authoritative proof that
                # no logical MMU tool is currently in the filament path. M865
                # loadout rows remain assigned after unloading and therefore
                # cannot be used to infer an active tool.
                if (
                    original_workflow == "filament_unload"
                    and workflow_is_terminal(record)
                    and str(record.get("state", "")).lower()
                    in ("closed", "skipped", "completed")
                ):
                    self._clear_active_tool_locked()
                if (
                    self._auto_pa_active
                    and original_workflow in PRESSURE_ADVANCE_PHASE_WORKFLOWS
                    and record.get("type") != "error"
                ):
                    # Present M976's nested operations as phases of one parent
                    # workflow. A nested unload/load completing must not make
                    # the main progress bar disappear before M976 itself ends.
                    record["workflow"] = "pressure_advance"
                    if workflow_is_terminal(record):
                        record["state"] = "active"
                record["received_at"] = now
                if (
                    record.get("workflow") != "pressure_advance"
                    and record.get("type") in ("notification", "progress")
                    and not record.get("code")
                    and (event_state in ("printing", "busy", "ready", "unknown")
                         or (record.get("workflow") == "printer"
                             and event_state in ("paused", "pausing", "resuming")))
                ):
                    # notify_status uses printer device state, not workflow
                    # lifecycle, and need not emit a matching close event.
                    record["legacy_expires_at"] = now + 15
                if previous_workflow.get("workflow") == record.get("workflow"):
                    record["phase_started_at"] = previous_workflow.get("phase_started_at", now)
                else:
                    record["phase_started_at"] = now
                sequence = int(record.get("seq", 0))
                previous = int(self._state["session"].get("last_seq", 0))
                if previous and sequence != previous + 1:
                    follow_up.extend(["@RME SESSION QUERY", "@RME DIALOG QUERY"])
                    follow_up.append("refresh_configuration:all")
                self._state["session"]["last_seq"] = sequence
                background_filtration = (
                    original_workflow == "filtration"
                    and record.get("type") != "error"
                    and event_state not in ("waiting", "failed")
                    and record.get("code") != "post_print"
                    and "post-print" not in str(record.get("message", "")).lower()
                )
                if background_filtration:
                    # Mid-print filtering is background activity, not a
                    # blocking workflow. Consume its sequence without hiding
                    # tool changes/calibration or leaving a permanent banner.
                    if (previous_workflow.get("workflow") == "filtration"
                            and (workflow_is_terminal(record)
                                 or previous_workflow.get("type") != "error"
                                 and previous_workflow.get("state") != "waiting")):
                        self._state["workflow"] = None
                elif _retain_extrusion_fault(previous_workflow, record):
                    retained = dict(previous_workflow)
                    retained["recovery"] = dict(record)
                    retained["updated_at"] = now
                    self._state["workflow"] = retained
                else:
                    self._state["workflow"] = dict(record)
                if record.get("workflow") == "pressure_advance":
                    self._auto_pa_active = not workflow_is_terminal(record)
                if (
                    record.get("type") == "error" or record.get("state") == "waiting"
                    or original_workflow == "indx_slot_selection" and not workflow_is_terminal(record)
                ):
                    # Recovery commands often block Marlin's ordinary command
                    # acknowledgement while waiting for an LCD choice. Query
                    # the guarded action list through the same out-of-band
                    # service path as pause/cancel or OctoPrint can deadlock
                    # behind the command whose error it is trying to resolve.
                    follow_up.append("query_dialog_priority")
                    if record.get("workflow") in STUCK_ACTION_WORKFLOWS:
                        follow_up.append("@RME STUCK QUERY")
                if workflow_is_terminal(record) and not _retain_extrusion_fault(previous_workflow, record):
                    if (self._state.get("prompt") or {}).get("kind") == "firmware":
                        self._state["prompt"] = None
            elif kind == "change":
                sequence = int(record.get("seq", 0))
                previous_sequence = int(self._state["session"].get("last_seq", 0))
                revision = int(record.get("revision", 0))
                previous_revision = int(
                    self._state["session"].get("configuration_revision", 0)
                )
                sequence_gap = bool(previous_sequence and sequence != previous_sequence + 1)
                revision_gap = bool(previous_revision and revision != previous_revision + 1)
                transaction = int(record.get("tx", 0) or 0)
                now = time.monotonic()
                self._suppressed_refresh_transactions = {
                    tx: expiry for tx, expiry in self._suppressed_refresh_transactions.items()
                    if expiry > now
                }
                suppress_refresh = bool(
                    record.get("origin") == "host"
                    and self._suppressed_refresh_transactions.pop(transaction, 0) > now
                )
                self._state["session"]["last_seq"] = sequence
                self._state["session"]["configuration_revision"] = revision
                if (
                    not suppress_refresh
                    and record.get("domain") == "manufacturer"
                    and record.get("key") == "custom"
                ):
                    self._state["manufacturers"]["profiles"][:] = [
                        item for item in self._state["manufacturers"]["profiles"]
                        if int(item.get("builtin", 0))
                    ]
                if sequence_gap or revision_gap:
                    follow_up.extend(["@RME SESSION QUERY", "@RME DIALOG QUERY"])
                    follow_up.append("refresh_configuration:all")
                elif not suppress_refresh:
                    follow_up.append(
                        "refresh_configuration:%s" % str(record.get("domain", ""))
                    )
            elif kind == "dialog":
                self._state["dialog"] = dict(record)
                route = str(record.get("workflow", "printer"))
                if route.startswith("indx"):
                    message = str(record.get("phase", route)).replace("_", " ").capitalize()
                    if route == "indx_tool_offset_calibration" and record.get("phase") == "failed":
                        message = ("Tool offset calibration failed; calibration has not passed. "
                                   "Choose from the recovery actions reported by the printer.")
                    self._state["workflow"] = dict(record, message=message, received_at=int(time.time()))
                elif route == "waste_bin":
                    message = {
                        "parking": "Parking to empty the purge bucket.",
                        "full": ("Purge bucket full. Empty and reinstall it before choosing Done. "
                                 "Ignore disables monitoring for this print only."),
                        "empty": "Empty and reinstall the purge bucket before choosing Done.",
                        "raising_bed": "Raising the bed after emptying the purge bucket.",
                        "heating": "Reheating the nozzle after emptying the purge bucket.",
                        "purging": "Priming the nozzle after emptying the purge bucket.",
                        "returning": "Returning to the print after emptying the purge bucket.",
                    }.get(record.get("phase"), "Check the purge bucket on the printer.")
                    self._state["workflow"] = dict(record, message=message, received_at=int(time.time()))
                elif route == "collision":
                    if record.get("phase") == "inspection":
                        message = ("Collision detected. Inspect the print and clear obstructions. "
                                   "Continue rehomes XY; cancel if the part has moved.")
                    elif record.get("state") == "waiting":
                        message = "Collision recovery stopped: XY homing needs attention. Retry or cancel."
                    else:
                        message = "Collision recovery: checking XY position before resuming."
                    self._state["workflow"] = dict(record, message=message, received_at=int(time.time()))
                elif str((self._state.get("workflow") or {}).get("workflow", "")).startswith(("indx", "waste_bin")):
                    self._state["workflow"] = None
                if route == "indx_slot_selection" and record.get("phase") == "select_slot" and record.get("state") == "active":
                    self._state["prompt"] = {
                        "kind": "firmware", "workflow": route, "actions": [],
                        "slot_selection": True, "message": "Select the dock for the detected INDX tool",
                        "updated": int(time.time()),
                    }
                elif (self._state.get("prompt") or {}).get("slot_selection"):
                    self._state["prompt"] = None
            elif kind == "prompt":
                # A native/background Ok prompt must not replace a job-owned
                # mapping/fallback decision (and cause PrintStarted to reopen it).
                if self._serial_preview:
                    pass  # Generic DIALOG/QUERY has neither the job nor the warning stage.
                elif self._toolmap_hold_active and not self._toolmap_validating and (self._state.get("dialog") or {}).get("workflow") == "tool_mapping":
                    self._state["prompt"] = self._toolmap_review_prompt or self._state.get("prompt")
                elif self._toolmap_hold_active and (
                        record["actions"] == ["Abort", "Print"] or
                        ((self._state.get("prompt") or {}).get("kind") == "toolmap" and (
                            not record["actions"] or record["actions"] == ["Ok"] and
                            (self._state.get("dialog") or {}).get("state") in (None, "idle")))):
                    pass
                elif record["actions"]:
                    workflow = self._state.get("workflow") or {}
                    message = workflow.get("message", "Printer action required")
                    if (workflow.get("workflow") == "indx_tool_offset_calibration"
                            and workflow.get("phase") == "failed" and record["actions"] == ["Continue"]):
                        message += " Continue closes this failed result; it does not pass or restart calibration."
                    self._state["prompt"] = {
                        "kind": "firmware",
                        "actions": record["actions"],
                        "workflow": workflow.get("workflow", "printer"),
                        "message": message,
                        "updated": int(time.time()),
                    }
                elif (self._state.get("prompt") or {}).get("kind") == "firmware" and not (self._state.get("prompt") or {}).get("slot_selection"):
                    self._state["prompt"] = None
            elif kind == "spooljoin":
                self._state["spooljoin"] = {"supported": True, "entries": [], "count": record.get("count", 0)}
            elif kind == "spooljoin_entry":
                self._state["spooljoin"]["entries"].append({
                    key: record[key] for key in ("index", "from", "to")
                })
            elif kind == "tune":
                # Delta frames require a contiguous negotiated baseline. A
                # dropped/out-of-order reply forces the next query to be full.
                sequence = record.get("seq")
                partial = record.get("delta") == 1
                if partial and (self._state["machine"].get("tune_delta") != 1
                                or type(sequence) is not int or self._tune_sequence is None
                                or sequence != ((self._tune_sequence + 1) & 0xffffffff)):
                    self._tune_sequence = None
                    self._tune_query_pending = False
                    return
                capacity = min(8, int(self._state["machine"].get("tool_capacity", 0)))
                keys = ("speed", "fan", "dock_fan", "dock_rpm", "heatbreak_pwm", "heatbreak_rpm", "part_fan_rpm",
                        "controller_fan_pwm", "controller_fan_rpm", "heatbreak_temp", "buddy_mcu", "buddy_board",
                        "head_mcu", "head_board", "head_ambient", "chamber_temp",
                        "bucket_tenths", "bucket_capacity", "bucket_threshold",
                        "enclosure_min_pwm", "chamber_heater", "chamber_limit", "heater_held", "heater_fault", "heater_fan_pwm",
                        "progress_percent", "progress_remaining", "host_percent", "stealth", "auto_pa", "printing", "light", "lcd", "screen_print", "chamber_print", "status_print", "material_cooling", "print_filter", "post_filter", "pellet_ejection_entry_only") + tuple("F%d" % i for i in range(capacity))
                changes = {key: record[key] for key in keys if key in record}
                if partial:
                    self._state["tune"].update(changes)
                else:
                    self._state["tune"] = changes
                    self._tune_full_after = time.monotonic() + 30
                self._tune_sequence = sequence if type(sequence) is int else None
                self._state["tune"]["updated"] = time.time()
                self._tune_query_pending = False
            elif kind == "host_progress":
                self._progress_pending_until = 0.0
                self._state['progress_sync'] = {key: record[key] for key in ('accepted', 'percent', 'remaining', 'paused') if key in record}
            elif kind == "toolmap":
                self._toolmap_supported = True
                self._toolmap_probe_sent = False
                self._state["toolmap"] = {
                    "enabled": record["enabled"],
                    "mapping": record["mapping"],
                }
                self._refresh_active_tool_locked()
            elif kind in ("lock", "theme"):
                self._state[kind] = {
                    key: value for key, value in record.items() if key != "record"
                }
            elif kind == "light":
                light = {
                    key: value for key, value in record.items() if key != "record"
                }
                if int(light.get("schema", 1)) >= 2:
                    light.update(states={}, policy={}, live={})
                self._state["light"] = light
            elif kind == "light_state":
                state_name = str(record.get("state", ""))
                if state_name in ("deep_idle", "idle", "active", "printing"):
                    states = self._state.setdefault("light", {}).setdefault("states", {})
                    states[state_name] = {
                        key: value for key, value in record.items()
                        if key not in ("record", "state")
                    }
            elif kind == "light_policy":
                self._state.setdefault("light", {})["policy"] = {
                    key: value for key, value in record.items() if key != "record"
                }
            elif kind == "light_live":
                self._state.setdefault("light", {})["live"] = {
                    key: value for key, value in record.items() if key != "record"
                }
            elif kind == "stats":
                self._stats_supported = True
                values = dict(self._state.get("stats", {}).get("values") or {})
                values.update({
                    key: value for key, value in record.items() if key != "record"
                })
                self._state["stats"] = {
                    "supported": True,
                    "updated": int(time.time()),
                    "values": values,
                }
            elif kind == "firmware_restart":
                self._firmware_handoff_started_at = time.monotonic()
                self._state["firmware"].update(
                    status="restarting", error=None,
                    reconnect_expected=bool(record.get("reconnect", 0)),
                    candidate=True, armed=True,
                    printer_stage_state="restarting",
                )
                if (
                    bool(record.get("reconnect", 0))
                    and self._firmware_reconnect_pending()
                ):
                    follow_up.append("begin_firmware_reconnect")
            elif kind == "firmware_status":
                self._apply_authoritative_firmware_locked(record)
            elif kind == "firmware_unstaged":
                self._apply_authoritative_firmware_locked({
                    "candidate": 0, "armed": 0, "state": "idle",
                })
            elif kind == "filament":
                filament = {key: value for key, value in record.items() if key != "record"}
                identity = (filament.get("user"), filament.get("slot"))
                existing = self._state["filaments"]
                existing[:] = [
                    item for item in existing
                    if (item.get("user"), item.get("slot")) != identity
                ]
                existing.append(filament)
                existing.sort(key=lambda item: (int(item.get("user", 0)), int(item.get("slot", 0))))
                if int(filament.get("user", 0)) == 1 and int(filament.get("slot", -1)) == 7:
                    pending = self._pending_provider_profile_sync
                    if pending:
                        actual = {
                            int(item.get("slot", -1)): item
                            for item in existing if int(item.get("user", 0)) == 1
                        }
                        mismatches = self._provider_profile_mismatches(
                            pending["expected"], actual
                        )
                        pending["mismatches"] = mismatches
                        follow_up.append(
                            "retry_provider_profile_sync"
                            if mismatches else "complete_provider_profile_sync"
                        )
            elif kind == "filament_assigned":
                # Current RME firmware acknowledges the profile and polymer
                # family as independent values. Fold that acknowledgement
                # into an existing loadout immediately; the trailing M865 Q
                # still supplies authoritative color/manufacturer metadata.
                tool = int(record.get("tool", -1))
                for item in self._state["loaded_filaments"]:
                    if int(item.get("tool", -1)) == tool:
                        material = str(record.get("material", ""))
                        profile = str(record.get("profile", ""))
                        item.update(
                            material=material,
                            profile=profile,
                            firmware_material=material,
                            firmware_profile=profile,
                            material_family_reported=True,
                        )
                        break
            elif kind == "manufacturer":
                profile = {key: value for key, value in record.items() if key != "record"}
                profiles = self._state["manufacturers"]["profiles"]
                identity = (int(profile.get("builtin", 0)), int(profile.get("slot", -1)))
                profiles[:] = [
                    item for item in profiles
                    if (int(item.get("builtin", 0)), int(item.get("slot", -1))) != identity
                ]
                profiles.append(profile)
                profiles.sort(key=lambda item: (-int(item.get("builtin", 0)), int(item.get("slot", 0))))
                # The current firmware emits all 50 built-ins before custom
                # profiles and loaded assignments. Its query has no explicit
                # terminator, so the final built-in is the stable completion
                # signal for a short, coalesced provider reconciliation.
                if int(profile.get("builtin", 0)) and int(profile.get("slot", -1)) == 49:
                    follow_up.append("sync_manufacturer_profiles")
            elif kind == "manufacturer_loaded":
                loaded_manufacturer = {
                    "tool": int(record.get("tool", 0)),
                    "name": "" if str(record.get("name", "")).lower() == "none" else str(record.get("name", "")),
                }
                loaded = self._state["manufacturers"]["loaded"]
                loaded[:] = [
                    item for item in loaded
                    if int(item.get("tool", -1)) != loaded_manufacturer["tool"]
                ]
                loaded.append(loaded_manufacturer)
                for item in self._state["loaded_filaments"]:
                    if int(item.get("tool", -1)) == loaded_manufacturer["tool"]:
                        item["vendor"] = loaded_manufacturer["name"]
                        item["manufacturer"] = loaded_manufacturer["name"]
            elif kind == "loaded_filament":
                loadout = {
                    key: value for key, value in record.items() if key != "record"
                }
                machine_manufacturer = next(
                    (
                        item.get("name", "")
                        for item in self._state["manufacturers"].get("loaded", [])
                        if int(item.get("tool", -1)) == int(loadout["tool"])
                    ),
                    "",
                )
                # Preserve the firmware's raw protocol identities before
                # provider metadata enriches the human-facing material field.
                # M976 validation must follow firmware state, not a provider's
                # best-effort interpretation of a seven-character alias.
                loadout.update(
                    firmware_material=loadout.get("material", ""),
                    firmware_profile=loadout.get("profile") or loadout.get("material", ""),
                    material_family_reported=bool(
                        loadout.get("material_family_reported", False)
                    ),
                )
                if str(loadout.get("vendor", "")).lower() == "none":
                    loadout["vendor"] = ""
                # Manufacturer assignments and M865 loadout lines are separate
                # streams and may arrive in either order. Retain the explicit
                # machine value so every reconciliation UI can show it.
                loadout["manufacturer"] = machine_manufacturer or loadout.get(
                    "vendor", ""
                )
                if machine_manufacturer:
                    loadout["vendor"] = machine_manufacturer
                # Provider metadata remains authoritative when the firmware's
                # seven-character alias identifies a published spool.
                provider_match = next(
                    (
                        item for item in (self._state["spoolmanager"].get("assigned_profiles", [])
                                          + self._state["spoolmanager"].get("published", []))
                        if item.get("alias") == loadout.get("profile")
                    ),
                    None,
                )
                if provider_match is None:
                    # Older persisted state has only the seven menu presets.
                    # Resolve an exact, unique alias from cached inventory too;
                    # never infer the loaded spool from material or selection.
                    profile = loadout.get("profile", "")
                    candidates = []
                    if re.fullmatch(r"(?:[A-Z0-9]{1,3}-[0-9A-Z]{3}|S[0-9A-Z]{6})", profile):
                        for item in self._state["spoolmanager"].get("inventory", []):
                            alias = spool_alias(item["material"], item["database_id"])
                            collision_alias = spool_alias(item["material"], item["database_id"], {alias})
                            if profile in (alias, collision_alias):
                                candidates.append(dict(item, alias=profile))
                    if len(candidates) == 1:
                        provider_match = candidates[0]
                if provider_match:
                    # Preserve actual firmware state. Provider metadata is a
                    # separate field until the explicit printer-side repair
                    # is acknowledged; never pretend a UI correction fixed
                    # the material used by firmware PA validation.
                    loadout.update(
                        firmware_alias=loadout.get("profile", ""),
                        provider_material=provider_match.get("material", ""),
                        material=provider_match.get("material", loadout.get("material", "")),
                        vendor=provider_match.get("vendor", ""),
                        display_name=provider_match.get("display_name", ""),
                        database_id=provider_match.get("database_id"),
                        provider=self._state["spoolmanager"].get("provider"),
                    )
                    if machine_manufacturer:
                        loadout["vendor"] = machine_manufacturer
                else:
                    loadout.update(
                        vendor=loadout.get("vendor", ""),
                        display_name="", provider="RME firmware",
                    )
                existing = self._state["loaded_filaments"]
                existing[:] = [
                    item for item in existing
                    if int(item.get("tool", -1)) != int(loadout["tool"])
                ]
                existing.append(loadout)
                existing.sort(key=lambda item: int(item["tool"]))
                # On MMU printers the connection-time MACHINE query can run
                # before MMU2::mmu2.Enabled() becomes true and therefore
                # report one logical tool. M865 emits only enabled virtual
                # tools, so a later T1..T4 loadout is authoritative evidence
                # that the profile must expose those shared-nozzle slots.
                observed_count = int(loadout["tool"]) + 1
                machine = self._state.get("machine", {})
                current_count = int(machine.get("logical_tools", 0))
                capacity = int(machine.get("tool_capacity", observed_count))
                if (
                    "logical_tools" in machine
                    and "tool_capacity" in machine
                    and current_count < observed_count <= capacity
                ):
                    machine["logical_tools"] = observed_count
                    machine.update(self._normalize_machine_topology(machine))
                    if observed_count > 1 and self._active_tool_was_single_tool_default:
                        # A connection made while MMU initialization was still
                        # incomplete can first look like a single-extruder
                        # machine. The provisional T0 default must not survive
                        # once virtual slots prove this is a shared-nozzle MMU.
                        self._clear_active_tool_locked()
                    apply_profile = self._settings.get_boolean(
                        ["auto_machine_profile"]
                    )
                self._refresh_active_tool_locked()
                self._defer(self._accept_firmware_spool, dict(record))
            elif kind == "rme_error":
                message = record["message"].lower()
                if "workflow=tool_review" in message:
                    self._toolmap_review_begin_pending = None
                if "workflow=tool_review" in message and "printer_busy" in message and self._toolmap_review_prompt:
                    if (str(self._state.get("session", {}).get("printer_state", "")).upper()
                            in ("PRINTING", "PAUSED", "ATTENTION")):
                        self._toolmap_review_prompt["native_state"] = "blocked"
                        self._toolmap_review_prompt["message"] = "The printer started before tool review opened. Cancel and restart this job; changing its mapping now is unsafe."
                    else:
                        self._toolmap_review_prompt["message"] = "Close the other printer dialog; mapping and fallback review will open automatically."
                if "unsupported" in message and "spool_join" in message:
                    self._state["spooljoin"] = {"supported": False, "entries": []}
                if "workflow=indx" in message:
                    follow_up.append("query_dialog_priority")
                unsupported_toolmap = (
                    "unsupported" in message and "tool_mapping" in message
                )
                if "stats" in message:
                    self._stats_supported = False
                    self._state["stats"]["supported"] = False
                if unsupported_toolmap:
                    # Tool mapping is optional on current shared-nozzle builds.
                    # Treat capability discovery as such and stop repeatedly
                    # injecting a query/error into later configuration batches.
                    self._toolmap_supported = False
                    self._toolmap_probe_sent = False
                elif not ("unsupported" in message and "spool_join" in message):
                    errors = self._state["errors"]
                    errors.append({
                        "message": record["message"], "time": int(time.time())
                    })
                    del errors[:-10]
            # Nested native filament dialogs can temporarily own the host UI,
            # without destroying/recreating the job's mapping/fallback review.
            if self._serial_preview:
                self._state["prompt"] = self._serial_preview["prompt"]
            elif self._toolmap_hold_active and not self._toolmap_validating and self._state.get("prompt") is None and self._toolmap_review_prompt:
                self._state["prompt"] = self._toolmap_review_prompt
        # The receive hook must remain memory-only; persistence and websocket
        # publication happen after returning control to OctoPrint's RX loop.
        self._schedule_publish()
        for item in follow_up:
            if item == "open_session":
                self._defer(self._open_session)
            elif item == "sync_spoolmanager":
                self._defer(self._sync_spoolmanager, True)
            elif item == "sync_spoolmanager_inventory":
                self._defer(self._sync_spoolmanager, True, False)
            elif item == "initialize_spool_sync":
                self._defer(self._initialize_spool_sync)
            elif item == "initialize_storage":
                self._defer(self._initialize_storage)
            elif item == "sync_manufacturer_profiles":
                self._schedule_manufacturer_profile_sync()
            elif item == "complete_provider_profile_sync":
                self._defer(self._complete_provider_profile_sync)
            elif item == "retry_provider_profile_sync":
                self._defer(self._retry_provider_profile_sync)
            elif item == "probe_stats":
                self._defer(self._probe_stats)
            elif item == "reconcile_firmware_stage":
                self._defer(self._reconcile_firmware_stage)
            elif item == "release_transfer_conflict":
                self._defer(self._release_transfer_conflict_hold)
            elif item == "begin_firmware_reconnect":
                self._defer(self._begin_firmware_reconnect, True)
            elif item == "query_dialog_priority":
                self._defer(
                    self._send_priority_service,
                    "@RME DIALOG QUERY",
                    "dialog_query",
                )
            elif item == "reconcile_printer_pause":
                self._defer(self._reconcile_printer_pause, dict(record), pause_reconcile_revision)
            elif item.startswith("refresh_configuration:"):
                self._schedule_configuration_refresh(item.split(":", 1)[1])
            else:
                self._defer(self._send_command, item)
        if apply_profile:
            self._defer(self._apply_machine_profile)

    @staticmethod
    def _normalize_machine_topology(machine):
        """Normalize logical-tool count and OctoPrint shared-nozzle topology.

        MMU firmware branches can report ``EXTRUDERS`` as the enabled count,
        which includes the shared extrusion path on some builds.  The virtual
        tool capacity is the authoritative count of addressable T indices.

        Current INDX firmware also reports ``single_nozzle=1`` because it has
        one hotend. INDX is nevertheless a toolchanger from OctoPrint's point
        of view: its virtual-tool capacity is eight and each tool must retain
        an independent offset. MMU capacity is five and shares one nozzle.
        """
        normalized = dict(machine or {})
        try:
            logical_tools = int(normalized.get("logical_tools", 0))
            tool_capacity = int(normalized.get("tool_capacity", 0))
            hotends = int(normalized.get("hotends", 0))
        except (TypeError, ValueError):
            return normalized
        if tool_capacity > 0 and logical_tools > tool_capacity:
            logical_tools = tool_capacity
            normalized["logical_tools"] = logical_tools
        if logical_tools <= 1:
            normalized["single_nozzle"] = 0
        elif hotends > 1 or tool_capacity >= 8:
            normalized["single_nozzle"] = 0
        elif hotends == 1 and 1 < tool_capacity <= 5:
            normalized["single_nozzle"] = 1
        return normalized

    # -- Protocol actions ---------------------------------------------------

    def _transport_recovery_required(self):
        with self._state_lock:
            return bool(self._state["firmware"].get("recovery_required"))

    def _firmware_reconnect_pending(self):
        """Return whether a plugin-requested update is awaiting a USB reboot."""
        with self._firmware_reconnect_lock:
            if (
                self._firmware_reconnect_armed
                and self._firmware_reconnect_deadline
                and time.monotonic() >= self._firmware_reconnect_deadline
            ):
                self._firmware_reconnect_armed = False
                self._firmware_reconnect_deadline = 0
                self._firmware_reconnect_disconnect_requested = False
                self._firmware_reconnect_connecting = False
                if self._firmware_reconnect_timer:
                    self._firmware_reconnect_timer.cancel()
                    self._firmware_reconnect_timer = None
            return bool(self._firmware_reconnect_armed)

    def sockjs_emit_hook(self, connection, user, message_type, payload):
        """Hide expected reboot connection notices, not server errors or state.

        Filtering at emission covers OctoPrint's own error popup before it is
        created, including browsers opened halfway through the reboot. The
        original events still reach backend listeners and remain in the logs.
        """
        if message_type != "event" or not isinstance(payload, dict):
            return True
        with self._firmware_reconnect_lock:
            expected = (
                self._firmware_reconnect_armed
                and time.monotonic() < self._firmware_reconnect_deadline
            )
        if not expected:
            return True
        event = payload.get("type")
        details = payload.get("payload")
        if not isinstance(details, dict):
            return True
        if event == "PrinterReset" and details.get("idle"):
            return False
        if event != "Error":
            return True
        reason = details.get("reason")
        if reason in ("connection", "autodetect", "timeout", "resend", "resend_loop"):
            return False
        # Older OctoPrint versions omit the reason for some serial failures.
        # Do not silence arbitrary errors, especially firmware/thermal faults.
        error = str(details.get("error") or "").lower()
        if not reason and any(text in error for text in (
            "no more candidates to test",
            "no working port/baudrate combination",
            "serial connection closed",
            "device reports readiness to read but returned no data",
            "no response from printer after",
            "failed to autodetect serial port",
            "could not open port",
        )):
            return False
        return True

    def _arm_firmware_reconnect(self):
        """Scope automatic reconnect to one explicit plugin flash request."""
        # connect() without arguments falls back to OctoPrint's saved default,
        # which may be 115200 even when this working connection used 1000000.
        # Preserve the selected rate, not the USB device path (it can change
        # on re-enumeration). Do not change an ordinary/manual connection.
        reconnect_options = host_compat.reconnect_options(getattr(self, "_printer", None))
        # If this RME installation now uses AUTO, run the same high-to-low
        # handshake on update reconnect instead of pinning a previous fallback.
        try:
            if self._settings.get_boolean(["auto_highest_baud"]):
                modern = self._settings.global_get(["printerConnection", "preferred", "connector"])
                if modern == "serial":
                    saved = (self._settings.global_get(
                        ["printerConnection", "preferred", "parameters"]) or {}).get("baudrate")
                elif not modern:
                    saved = self._settings.global_get(["serial", "baudrate"])
                else:
                    saved = None
                if saved == 0:
                    reconnect_options.get("parameters", reconnect_options)["baudrate"] = 0
        except (AttributeError, TypeError):
            pass
        with self._firmware_reconnect_lock:
            self._firmware_reconnect_options = reconnect_options
            if self._firmware_reconnect_timer:
                self._firmware_reconnect_timer.cancel()
                self._firmware_reconnect_timer = None
            self._firmware_reconnect_armed = True
            self._firmware_reconnect_deadline = (
                time.monotonic() + FIRMWARE_RECONNECT_TIMEOUT_SECONDS
            )
            self._firmware_reconnect_disconnect_requested = False
            self._firmware_reconnect_connecting = False

    def _cancel_firmware_reconnect(self):
        """Cancel the update-only retry window without affecting normal links."""
        with self._firmware_reconnect_lock:
            self._firmware_reconnect_armed = False
            self._firmware_reconnect_deadline = 0
            self._firmware_reconnect_disconnect_requested = False
            self._firmware_reconnect_connecting = False
            if self._firmware_reconnect_timer:
                self._firmware_reconnect_timer.cancel()
                self._firmware_reconnect_timer = None

    def _complete_firmware_reconnect(self):
        """Finish an expected update reconnect when OctoPrint reports CONNECTED."""
        if not self._firmware_reconnect_pending():
            return False
        self._cancel_firmware_reconnect()
        self._firmware_handoff_started_at = 0
        with self._state_lock:
            self._state["firmware"].update(
                status="reconnected", error=None, reconnect_expected=False,
            )
        self._logger.info("Printer reconnected after the firmware update restart")
        return True

    def _begin_firmware_reconnect(self, disconnect_first=False):
        """Gracefully hand off a firmware reboot and start bounded retries."""
        if not self._firmware_reconnect_pending() or self._stop.is_set():
            return False
        with self._state_lock:
            self._state["firmware"].update(
                status="restarting", error=None, reconnect_expected=True,
            )
            connected = bool(self._state.get("connected"))
        self._publish()

        should_disconnect = False
        if disconnect_first and connected:
            with self._firmware_reconnect_lock:
                if not self._firmware_reconnect_disconnect_requested:
                    self._firmware_reconnect_disconnect_requested = True
                    should_disconnect = True
        if should_disconnect:
            disconnect = getattr(self._printer, "disconnect", None)
            if callable(disconnect):
                try:
                    # Leaving before the USB device disappears prevents normal
                    # serial timeouts from being presented as a printer error.
                    disconnect()
                except Exception:
                    self._logger.warning(
                        "Could not gracefully disconnect for firmware restart",
                        exc_info=True,
                    )
        self._schedule_firmware_reconnect(
            FIRMWARE_RECONNECT_INITIAL_DELAY_SECONDS
        )
        return True

    def _schedule_firmware_reconnect(self, delay):
        with self._firmware_reconnect_lock:
            if (
                not self._firmware_reconnect_armed
                or self._stop.is_set()
                or self._firmware_reconnect_timer is not None
            ):
                return False
            timer = threading.Timer(delay, self._attempt_firmware_reconnect)
            timer.daemon = True
            self._firmware_reconnect_timer = timer
            timer.start()
        return True

    def _attempt_firmware_reconnect(self):
        """Make one OctoPrint reconnect attempt and reschedule if necessary."""
        with self._firmware_reconnect_lock:
            self._firmware_reconnect_timer = None
            armed = self._firmware_reconnect_armed
            expired = time.monotonic() >= self._firmware_reconnect_deadline
            connecting = self._firmware_reconnect_connecting
        if not armed or self._stop.is_set():
            return False
        with self._state_lock:
            connected = bool(self._state.get("connected"))
        if connected:
            self._complete_firmware_reconnect()
            return True
        if expired:
            self._cancel_firmware_reconnect()
            with self._state_lock:
                self._state["firmware"].update(
                    status="reconnect_timeout", error=None,
                    reconnect_expected=False,
                )
            self._logger.warning(
                "Firmware update reconnect window expired; manual connection is available"
            )
            self._persist_and_publish()
            return False

        if connecting:
            # OctoPrint can remain in Connecting indefinitely when the serial
            # device exists but never answers its handshake. Tear down that
            # attempt before retrying so connect() is not a permanent no-op.
            disconnect = getattr(self._printer, "disconnect", None)
            if callable(disconnect):
                try:
                    self._logger.warning(
                        "Firmware update reconnect handshake stalled; resetting it"
                    )
                    disconnect()
                except Exception:
                    self._logger.info(
                        "Could not reset stalled firmware reconnect attempt",
                        exc_info=True,
                    )
            with self._firmware_reconnect_lock:
                if self._firmware_reconnect_armed:
                    self._firmware_reconnect_connecting = False
            self._schedule_firmware_reconnect(
                FIRMWARE_RECONNECT_INITIAL_DELAY_SECONDS
            )
            return True

        connect = getattr(self._printer, "connect", None)
        connect_started = False
        if callable(connect):
            try:
                self._logger.info("Trying to reconnect after firmware update restart")
                connect(**getattr(self, "_firmware_reconnect_options", {}))
                connect_started = True
                with self._firmware_reconnect_lock:
                    if self._firmware_reconnect_armed:
                        self._firmware_reconnect_connecting = True
            except Exception:
                self._logger.info(
                    "Firmware update reconnect attempt was not ready",
                    exc_info=True,
                )
                with self._firmware_reconnect_lock:
                    self._firmware_reconnect_connecting = False
        self._schedule_firmware_reconnect(
            FIRMWARE_RECONNECT_HANDSHAKE_TIMEOUT_SECONDS
            if connect_started
            else FIRMWARE_RECONNECT_INTERVAL_SECONDS
        )
        return True

    def _stop_transfer_for_recovery(self):
        """Stop local writers without guessing whether the receiver is in raw mode."""
        self._require_print_idle("Transfer recovery")
        self._firmware_file_cancel.set()
        if self._uploader:
            self._uploader.cancel()
        if self._file_service:
            self._file_service.cancel()
        with self._state_lock:
            self._state["firmware"].update(
                status="error", recovery_required=True, flash_after_stage=False,
                error="Transfer stopped. Power-cycle the printer, then confirm the reboot or reconnect.",
            )
            partial = self._state["storage"].get("partial")
            if partial:
                partial.update(status="interrupted", recovery_active=False)
        # Close the descriptor before releasing any waiter. Never enqueue an
        # ASCII ABORT/M112 into an unknown raw receiver. Durable sources and
        # printer partials remain intact for a later Resume or Discard.
        self._disconnect_for_transport_recovery()
        if self._file_service:
            self._file_service.reset("Transfer stopped for printer reboot")
        self._persist_and_publish()

    def _clear_transport_recovery(self, evidence):
        """Unlock RME traffic only after observed or user-confirmed reboot."""
        with self._state_lock:
            if not self._state["firmware"].get("recovery_required"):
                return False
            self._state["firmware"].update(
                status="idle", error=None, recovery_required=False,
                progress=0, offset=0, staged_path=None,
                flash_after_stage=False, reconnect_expected=False,
            )
        if self._file_service:
            self._file_service.reset("Printer reboot confirmed")
        self._logger.warning("Released RME transport lock: %s", evidence)
        self._persist_and_publish()
        return True

    def _disconnect_for_transport_recovery(self):
        """Keep OctoPrint offline while firmware raw mode is uncertain."""
        disconnect = getattr(self._printer, "disconnect", None)
        if not callable(disconnect):
            self._logger.error(
                "OctoPrint cannot disconnect the uncertain RME transport"
            )
            return
        try:
            disconnect()
        except Exception:
            self._logger.exception(
                "Could not disconnect the uncertain RME transport"
            )

    def _send_command(self, command):
        if self._transport_recovery_required():
            raise RuntimeError(
                "Printer reboot required; RME command transmission is locked"
            )
        if not self._printer.is_operational():
            raise RuntimeError("Printer is not connected")
        command_text = str(command or "")
        file_transport_command = command_text.startswith(
            ("@RME FILE ", "@RME FIRMWARE ")
        )
        if (
            self._file_service
            and self._file_service.busy
            and not file_transport_command
        ):
            raise RuntimeError(
                "RME configuration traffic is deferred during a file transfer"
            )
        binary_marker = command_text.startswith("@RME FILE RAW_SESSION token=")
        tags = {"plugin:rme_compatibility"}
        if binary_marker:
            # READY starts the firmware's raw inactivity deadline. Bypass the
            # ordinary command backlog so the local writer reservation runs
            # immediately instead of arriving after that deadline expires.
            tags.add("rme:binary_session")
        self._printer.commands(command, tags=tags, force=binary_marker)

    def _send_commands(self, commands):
        if self._transport_recovery_required():
            raise RuntimeError(
                "Printer reboot required; RME command transmission is locked"
            )
        if not self._printer.is_operational():
            raise RuntimeError("Printer is not connected")
        command_list = list(commands)
        if self._file_service and self._file_service.busy and any(
            not str(command or "").startswith(("@RME FILE ", "@RME FIRMWARE "))
            for command in command_list
        ):
            raise RuntimeError(
                "RME configuration traffic is deferred during a file transfer"
            )
        self._printer.commands(
            command_list, tags={"plugin:rme_compatibility"}
        )

    def _with_transaction(self, command, suppress_refresh=False):
        """Attach the firmware's nonzero mutation correlation identifier."""
        with self._state_lock:
            self._transaction = (self._transaction + 1) & 0xFFFFFFFF
            if not self._transaction:
                self._transaction = 1
            transaction = self._transaction
            if suppress_refresh:
                now = time.monotonic()
                self._suppressed_refresh_transactions = {
                    tx: expiry for tx, expiry in self._suppressed_refresh_transactions.items()
                    if expiry > now
                }
                self._suppressed_refresh_transactions[transaction] = now + 120
        return "%s tx=%d" % (command, transaction)

    def _configuration_queries(self, domain=None):
        """Return the minimum snapshot queries for one RME change domain."""
        toolmap_queries = []
        with self._state_lock:
            if (
                domain in (None, "toolmap")
                and self._toolmap_supported is not False
                and not self._toolmap_probe_sent
            ):
                self._toolmap_probe_sent = True
                toolmap_queries = ["@RME TOOLMAP QUERY"]
        queries = {
            "spooljoin": ["@RME SPOOLJOIN QUERY"] if self._state["spooljoin"].get("supported") is not False else [],
            "lock": ["@RME LOCK QUERY"],
            "theme": ["@RME THEME QUERY"],
            "light": ["@RME LIGHT QUERY"],
            "filament": ["@RME FILAMENT QUERY", "M865 Q"],
            "color": ["M865 Q"],
            "manufacturer": ["@RME MANUFACTURER QUERY", "M865 Q"],
            "toolmap": toolmap_queries,
        }
        if domain in queries:
            return list(queries[domain])
        result = []
        for name in ("lock", "theme", "light", "filament", "manufacturer", "toolmap", "spooljoin"):
            for command in queries[name]:
                if command not in result:
                    result.append(command)
        return result

    def _schedule_configuration_refresh(self, domain):
        """Collapse a burst of revision events into minimal domain queries."""
        with self._configuration_timer_lock:
            self._configuration_domains.add(domain or "all")
            if self._configuration_timer is not None:
                return

            def refresh():
                if self._print_job_active() or self._printer_transfer_active():
                    # Preserve the accumulated domains and retry later without
                    # placing snapshot traffic ahead of streamed print G-code
                    # or inside a negotiated FILE transport session.
                    with self._configuration_timer_lock:
                        if self._stop.is_set():
                            self._configuration_timer = None
                            return
                        self._configuration_timer = threading.Timer(2.0, refresh)
                        self._configuration_timer.daemon = True
                        self._configuration_timer.start()
                    return
                with self._configuration_timer_lock:
                    domains = set(self._configuration_domains)
                    self._configuration_domains.clear()
                    self._configuration_timer = None
                commands = self._configuration_queries() if "all" in domains else []
                if not commands:
                    for changed_domain in sorted(domains):
                        for command in self._configuration_queries(changed_domain):
                            if command not in commands:
                                commands.append(command)
                if commands:
                    try:
                        self._send_commands(commands)
                    except RuntimeError:
                        if self._printer_transfer_active() or self._print_job_active():
                            for domain in domains:
                                self._schedule_configuration_refresh(domain)
                        else:
                            self._logger.exception("RME configuration refresh failed")
                    except Exception:
                        self._logger.exception("RME configuration refresh failed")

            self._configuration_timer = threading.Timer(0.1, refresh)
            self._configuration_timer.daemon = True
            self._configuration_timer.start()

    def _request_priority_control(self, action):
        """Queue one idempotent pause/resume/cancel on OctoPrint's fast path."""
        commands = {"pause": "M601", "resume": "M602", "cancel": "M604"}
        if action not in commands:
            raise ValueError("Unknown priority control action: %s" % action)
        if self._selected_job_is_host_control_macro():
            return False
        with self._state_lock:
            if not (self._state.get("connected") and self._state.get("supported")):
                return False
            if self._state["firmware"].get("recovery_required"):
                return False
            # Each resume permits a later pause and vice versa. Cancel remains
            # latched until the job ends so duplicate API/events are harmless.
            if action == "pause":
                self._priority_controls_sent.discard("resume")
            elif action == "resume":
                self._priority_controls_sent.discard("pause")
            if action in self._priority_controls_sent:
                return False
            self._resume_confirmed_context = None
            if action in ("pause", "resume"):
                self._firmware_completed_controls.discard("resume" if action == "pause" else "pause")
            self._priority_controls_sent.add(action)
            self._control_revision += 1
            revision = self._control_revision
            self._priority_control_revisions[action] = revision
            if action in self._firmware_control_boundaries:
                self._firmware_control_boundaries[action] = revision
        self._defer(self._send_priority_control, action, commands[action], revision)
        return True

    def _send_priority_control(self, action, command, revision=None):
        """Submit a service command to the forced, out-of-band send hook."""
        try:
            with self._state_lock:
                if revision is not None and (revision != self._priority_control_revisions.get(action) or action not in self._priority_controls_sent):
                    return
                send_revision = self._priority_control_revisions.get(action, self._control_revision)
            self._printer.commands(
                command,
                tags={
                    "plugin:rme_compatibility",
                    "rme:priority_control",
                    "trigger:rme.fast_%s" % action,
                    "rme:control_revision:%d" % send_revision,
                },
                force=True,
            )
        except Exception:
            with self._state_lock:
                if revision is None or self._priority_control_revisions.get(action) == revision:
                    self._priority_controls_sent.discard(action)
            raise

    def _send_priority_service(self, command, trigger="service"):
        """Submit one guarded RME recovery command out of band.

        Dialog queries and responses must remain usable while a blocking MMU,
        filament, or tool-change G-code is waiting for its firmware prompt.
        """
        self._send_priority_services([command], trigger)

    def _send_priority_services(self, commands, trigger="service"):
        command_list = list(commands)
        self._printer.commands(
            command_list[0] if len(command_list) == 1 else command_list,
            tags={
                "plugin:rme_compatibility",
                "rme:priority_control",
                "trigger:rme.%s" % trigger,
            },
            force=True,
        )

    def _schedule_post_connect_reconciliation(self, generation, attempt):
        """Re-query topology after MMU startup without polling indefinitely."""
        delays = (3.0, 7.0, 15.0)
        if attempt >= len(delays) or self._stop.is_set():
            return

        def reconcile():
            with self._state_lock:
                current = self._connection_generation
                connected = bool(self._state.get("connected"))
            if current != generation or not connected or self._stop.is_set():
                return
            try:
                if not self._print_job_active() and not self._printer_transfer_active():
                    self._send_commands([
                        "@RME MACHINE QUERY",
                        "M865 Q",
                        "@RME LIGHT QUERY",
                    ])
                    self._send_priority_service(
                        "@RME DIALOG QUERY", "dialog_query"
                    )
            except Exception:
                self._logger.debug(
                    "Post-connect MMU reconciliation attempt %d deferred",
                    attempt + 1,
                    exc_info=True,
                )
            self._schedule_post_connect_reconciliation(
                generation, attempt + 1
            )

        timer = threading.Timer(delays[attempt], reconcile)
        timer.daemon = True
        timer.start()

    def _force_send_rme_control(self, comm_instance, command, gcode):
        """Write an RME service command without waiting for the prior ``ok``.

        OctoPrint's public ``force=True`` API skips its command queue but still
        enters the send queue, whose worker normally waits for an acknowledgement.
        Its bundled Action Command Prompt plugin uses these same protected comm
        primitives for an emergency M876 response. RME discovery is our separate
        capability gate for the firmware's reserved priority-command receiver.
        """
        use_up_clear = getattr(comm_instance, "_use_up_clear", None)
        do_send = getattr(comm_instance, "_do_send", None)
        continue_sending = getattr(comm_instance, "_continue_sending", None)
        if not callable(use_up_clear) or not callable(do_send):
            self._logger.warning(
                "OctoPrint does not expose its out-of-band send primitives; "
                "%s will use the normal forced send queue", command
            )
            return None
        used_up_clear = use_up_clear(gcode)
        raw_send = getattr(comm_instance, "_do_send_without_checksum", None)
        send_lock = getattr(comm_instance, "_sendingLock", None)
        recovery_frame = re.match(r"^\s*(?:@RME\s|M(?:108|112|410|524|601|602|604|876|1601)(?:\s|$))", command, re.I)
        if recovery_frame and callable(raw_send) and send_lock is not None:
            # Do not consume the streamed job's line number: when its FIFO is
            # full, the next job line may be awaiting Resend. Recovery must
            # still work without skipping or acknowledging that unsaved line.
            with send_lock:
                raw_send(command.encode(getattr(comm_instance, "_serial_encoding", "ascii"), errors="replace"))
        else:
            do_send(command, gcode=gcode)
        if not used_up_clear and callable(continue_sending):
            continue_sending()
        return (None,)

    def _refresh_active_tool_locked(self):
        """Resolve active logical tool, physical mapping, and filament details.

        Callers hold ``_state_lock``. Firmware M865 metadata is authoritative;
        SpoolManager is a fallback while a fresh query is still in flight.
        """
        active = self._state["active_tool"]
        logical = active.get("logical")
        if logical is None:
            return
        logical = int(logical)
        toolmap = self._state.get("toolmap") or {}
        mapping = toolmap.get("mapping") or {}
        physical = (
            mapping.get(logical, mapping.get(str(logical), logical))
            if toolmap.get("enabled") else logical
        )
        physical = int(physical)
        loadout = next(
            (
                item for item in self._state.get("loaded_filaments", [])
                if int(item.get("tool", -1)) == physical
            ),
            None,
        )
        if loadout is None:
            loadout = next(
                (
                    item for item in self._state.get("spoolmanager", {}).get("selected", [])
                    if int(item.get("tool", -1)) == physical
                ),
                {},
            )
        color = loadout.get("color")
        active.update(
            logical=logical,
            physical=physical,
            material=loadout.get("material"),
            color_name=loadout.get("color_name") or loadout.get("display_name"),
            color=color if self._valid_color(color) else None,
        )

    def _clear_active_tool_locked(self):
        """Clear the last Tn after firmware confirms the filament path empty."""
        self._state["active_tool"] = self._empty_state()["active_tool"]
        self._active_tool_was_single_tool_default = False

    def _set_active_tool_locked(self, logical):
        """Update active-tool details while the caller owns ``_state_lock``."""
        self._active_tool_was_single_tool_default = False
        self._state["active_tool"]["logical"] = int(logical)
        self._state["active_tool"]["updated"] = int(time.time())
        self._refresh_active_tool_locked()

    @staticmethod
    def _workflow_tool(record):
        """Read a logical tool/slot from current and forward-compatible events."""
        for key in ("logical_tool", "tool", "slot"):
            value = record.get(key)
            if value is None:
                continue
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if value >= 0:
                return value
        message = str(record.get("message", ""))
        match = re.search(
            r"(?:^|\s)(?:tool\s+|slot\s+|T)(\d+)(?:\s|$)",
            message,
            re.IGNORECASE,
        )
        return int(match.group(1)) if match else None

    @staticmethod
    def _workflow_reports_no_tool(record):
        """Recognize the explicit parked/no-tool state used by XL and INDX."""
        for key in ("logical_tool", "tool", "slot"):
            value = record.get(key)
            if value is None:
                continue
            if str(value).strip().lower() in ("none", "no_tool", "notool", "parked"):
                return True
            try:
                if int(value) < 0:
                    return True
            except (TypeError, ValueError):
                pass
        message = str(record.get("message", ""))
        return bool(re.search(
            r"\b(?:no tool|tool parked|parked tool|tool unloaded|unloaded tool)\b",
            message,
            re.IGNORECASE,
        ))

    def _start_pressure_advance_workflow(self, batch=True):
        """Show M976 while firmware performs its nested blocking workflows."""
        now = int(time.time())
        with self._state_lock:
            self._pa_abort_requested = False
            self._auto_pa_active = True
            self._auto_pa_batch = batch
            self._state["workflow"] = {
                "record": "event",
                "type": "progress",
                "workflow": "pressure_advance",
                "state": "active",
                "progress": 0,
                "message": "Automatic pressure-advance calibration",
                "received_at": now,
                "phase_started_at": now,
                "synthetic": True,
            }
        self._schedule_publish()

    def _observe_pressure_advance_output(self, line):
        """Close or advance the M976 fallback using its stable serial records."""
        if not line:
            return
        accepted = re.match(
            r"^PA_CALIBRATION\s+batch\s+accepted(?:\s|$)", line, re.IGNORECASE
        )
        terminal = re.match(
            r"^PA_CALIBRATION\s+(?:batch\s+(?:complete|cached)|skipped|aborted)(?:\s|[;]|$)",
            line,
            re.IGNORECASE,
        ) or re.match(r"^Error:\s*M976(?:\s|$)", line, re.IGNORECASE)
        single_result = re.match(
            r"^PA_CALIBRATION\s+(?:cached\s+result=|anchor\s+slot\s+cleared=|tool=\d+\s+slot=\d+\s+(?:result|fallback)=)",
            line, re.IGNORECASE,
        )
        temperature_point = re.match(
            r"^PA_CALIBRATION\s+temperature_point\s+tool=(\d+)\s+slot=(\d+)"
            r"\s+temperature=(\d+)\s+point=(\d+)\s+points=(\d+)(?:\s|$)",
            line, re.IGNORECASE,
        )
        if not accepted and not terminal and not single_result and not temperature_point:
            return
        changed = False
        with self._state_lock:
            if self._auto_pa_active and re.match(r"^PA_CALIBRATION\s+aborted(?:\s|$)", line, re.IGNORECASE):
                self._pa_abort_requested = True
            if re.match(r"^PA_CALIBRATION\s+batch\s+complete(?:\s|$)", line, re.IGNORECASE):
                self._pa_abort_requested = False
            if not self._auto_pa_active:
                return
            if accepted:
                self._auto_pa_batch = True
            if single_result and not self._auto_pa_batch:
                terminal = True
            workflow = self._state.get("workflow") or {}
            if temperature_point and workflow.get("workflow") == "pressure_advance":
                tool, slot, temperature, point, points = map(int, temperature_point.groups())
                if 0 <= tool < 8 and 0 <= slot < 8 and 170 <= temperature <= 300 and 1 <= point <= points <= 8:
                    workflow = dict(workflow)
                    workflow.update(
                        message="Auto PA: Tool %d, %d°C (temperature %d/%d)" % (
                            tool + 1, temperature, point, points),
                        received_at=int(time.time()),
                    )
                    self._state["workflow"] = workflow
                    changed = True
            elif accepted and workflow.get("workflow") == "pressure_advance":
                workflow = dict(workflow)
                workflow.update(
                    progress=max(2, int(workflow.get("progress", 0) or 0)),
                    message="Automatic pressure-advance calibration started",
                    received_at=int(time.time()),
                )
                self._state["workflow"] = workflow
                changed = True
            elif terminal:
                self._auto_pa_active = False
                if workflow.get("workflow") == "pressure_advance":
                    self._state["workflow"] = None
                changed = True
        if changed:
            self._schedule_publish()

    def _cancel_aborted_pa_print(self):
        """Use normal cancellation, never continue a job after aborted M976."""
        if self._print_job_active():
            self._printer.cancel_print()

    def _filament_report(self):
        """Build OrcaSlicer's provider-neutral ``data.tools`` response shape."""
        with self._state_lock:
            provider = self._state["spoolmanager"].get("provider") or "internal"
            selected = copy.deepcopy(self._state["spoolmanager"].get("selected", []))
            loaded = copy.deepcopy(self._state.get("loaded_filaments", []))
            inventory = copy.deepcopy(self._state["spoolmanager"].get("inventory", []))
            machine_count = int(self._state.get("machine", {}).get("logical_tools", 0))
            active_tool = copy.deepcopy(self._state["active_tool"])
            tool_mapping = copy.deepcopy(self._state["toolmap"])
            stats = copy.deepcopy(self._state["stats"])
            updated = self._state["spoolmanager"].get("last_sync")
        selected_by_tool = {int(item["tool"]): item for item in selected}
        loaded_by_tool = {int(item["tool"]): item for item in loaded}
        highest = max(list(selected_by_tool) + list(loaded_by_tool) + [-1]) + 1
        count = max(machine_count, highest)
        tools = []
        for tool in range(count):
            item = selected_by_tool.get(tool)
            if item is not None:
                tools.append({
                    "name": item.get("display_name", ""),
                    "material": item.get("material", ""),
                    "color": item.get("color", ""),
                    "color_name": item.get("color_name", ""),
                    "vendor": item.get("vendor", ""),
                    "spool_id": str(item.get("database_id", "")),
                    "provider": provider,
                })
                continue
            firmware = loaded_by_tool.get(tool) or {}
            tools.append({
                "name": firmware.get("display_name") or firmware.get("material", ""),
                "material": firmware.get("material", ""),
                "color": firmware.get("color", ""),
                "color_name": firmware.get("color_name", ""),
                "vendor": firmware.get("vendor", ""),
                "spool_id": str(firmware.get("database_id") or ""),
                "provider": firmware.get("provider") or "RME firmware",
            })
        spools = []
        for item in inventory:
            cleaned = {key: value for key, value in item.items() if not key.startswith("_")}
            cleaned.update(
                spool_id=str(item.get("database_id", "")),
                name=item.get("display_name", ""),
                provider=provider,
            )
            spools.append(cleaned)
        return {
            "schema": "rme-filament-report-v1",
            "provider": provider,
            "data": {"tools": tools, "spools": spools},
            "active_tool": active_tool,
            "stats": stats,
            "tool_mapping": tool_mapping,
            "loaded_filaments": loaded,
            "updated": updated,
        }

    def _set_active_tool(self, logical):
        """Publish the tool selected by a transmitted ``Tn`` command."""
        with self._state_lock:
            self._set_active_tool_locked(logical)
        self._schedule_publish()

    def _open_session(self):
        legacy = 1 if self._settings.get_boolean(["legacy_notifications"]) else 0
        self._send_session_command("@RME SESSION OPEN events=31 legacy=%d" % legacy)

    def _send_session_command(self, command):
        # Cancellation can discard a queued command before its final ok. Keep
        # polling out of band until the terminal firmware snapshot releases
        # OctoPrint's cancellation callback/marker. A retained result screen
        # and asynchronous filtration must not hold this handshake hostage.
        try:
            active = self._printer.get_state_id() in (
                "STARTING", "PRINTING", "PAUSING", "PAUSED", "RESUMING", "CANCELLING", "FINISHING",
            )
        except AttributeError:
            active = False
        if active:
            self._send_priority_service(command, "session_recovery")
        else:
            self._send_command(command)

    def _reconcile_printer_pause(self, record, revision=None):
        """Recover missed actions using a precise, current firmware snapshot.

        Use OctoPrint's printer-completed pause path, not another M601. The
        normal path waits for M400/M114 in the held job FIFO and can never
        complete when firmware has already parked the tool.
        """
        with self._state_lock:
            if revision is not None and revision != self._control_revision:
                return
            if not (self._state.get("supported") and self._state.get("connected")):
                return
            session = self._state["session"]
            if not session.get("active"):
                return
            if any(session.get(key) != record.get(key) for key in ("printer_state", "pause_phase")):
                return  # A newer snapshot superseded this deferred callback.
        comm = self._rme_comm
        if comm is None or not callable(getattr(comm, "setPause", None)):
            return
        host_state = self._printer.get_state_id()
        phase = record.get("pause_phase")
        if host_state == "CANCELLING":
            # Post-print filtration is independent of the print lifecycle.
            # A terminal firmware snapshot may recover a missed cancel-position
            # callback, but can never declare a moving/stopping printer done.
            terminal = phase == "none" and record.get("printer_state") in ("STOPPED", "FINISHED", "IDLE")
            complete = getattr(comm, "_cancel_preparation_done", None)
            if terminal and callable(complete) and self._cancel_reconcile_lock.acquire(blocking=False):
                try:
                    current = getattr(comm, "_currentFile", None)
                    if self._printer.get_state_id() == "CANCELLING" and current is not None:
                        if not current.done:
                            self._logger.info("Firmware is %s; completing host cancellation independently of post-print filtering", record["printer_state"])
                            # Use core's callback/marker path. Do not fake ACKs,
                            # force OPERATIONAL, or bypass pending serial cleanup.
                            complete(check_timer=False)
                        self._advance_terminal_cancel_queue(comm, current, record)
                finally:
                    self._cancel_reconcile_lock.release()
            return
        if host_state not in ("PRINTING", "PAUSING", "PAUSED", "RESUMING"):
            return  # Never resurrect a cancelled, finished, or disconnected job.
        if phase in ("pausing", "paused"):
            with self._state_lock:
                if not self._pause_reason.active:
                    self._pause_reason.pause()
                self._state["pause"] = self._pause_reason.snapshot()
                if phase == "paused":
                    self._priority_controls_sent.discard("resume")
            if phase == "pausing":
                if host_state in ("PRINTING", "RESUMING"):
                    comm.setPause(True)
            elif host_state != "PAUSED":
                with self._state_lock:
                    self._firmware_completed_controls.add("pause")
                if host_state == "PAUSING":
                    comm._pause_preparation_done(check_timer=False, suppress_script=True)
                else:
                    comm.setPause(True, local_handling=False)
                # Only the firmware's stable completion can bypass the queued
                # finalization marker. Pausing is NOT permission to resume.
                if comm.getState() == comm.STATE_PAUSING:
                    comm._changeState(comm.STATE_PAUSED)
            self._send_priority_service("@RME DIALOG QUERY", "pause_recovery")
        elif phase == "none" and record.get("printer_state") == "PRINTING" and host_state in ("PAUSED", "RESUMING"):
            with self._state_lock:
                self._firmware_completed_controls.add("resume")
                self._state["pause"] = self._pause_reason.resume()
            self._confirmed_firmware_resume(comm)
            comm.setPause(False, local_handling=False)
            self._advance_confirmed_resume_queue(comm, record)
        self._schedule_publish()

    def _confirmed_firmware_resume(self, comm):
        """Retire only the old pause capture after physical resume is confirmed."""
        with self._state_lock:
            if not (self._state.get("connected") and self._state.get("supported")):
                return
        host_state = getattr(self._printer, "get_state_id", lambda: None)()
        if host_state not in ("PAUSED", "RESUMING", "PRINTING"):
            return
        mutex = getattr(comm, "_pause_mutex", None)
        if mutex is not None:
            with mutex:
                timer = getattr(comm, "_pause_position_timer", None)
                if timer is not None:
                    timer.cancel()
                    comm._pause_position_timer = None
                comm._record_pause_data = False
        with self._state_lock:
            self._firmware_completed_controls.discard("pause")
            self._state["pause"] = self._pause_reason.resume()
            workflow = self._state.get("workflow") or {}
            if (workflow.get("workflow") == "filament_runout"
                    or (workflow.get("workflow") == "printer"
                        and workflow.get("legacy_expires_at"))):
                self._state["workflow"] = None
            if (self._state.get("prompt") or {}).get("workflow") == "filament_runout":
                self._state["prompt"] = None
            self._resume_confirmed_context = (
                comm, self._connection_generation, self._control_revision,
                getattr(comm, "_currentFile", None),
            )
        self._schedule_publish()
        self._schedule_confirmed_resume_advance(comm)

    def _schedule_confirmed_resume_advance(self, comm):
        """Coalesce kicks after physical completion, never during reheating."""
        if getattr(getattr(self, "_printer", None), "get_state_id", lambda: None)() != "RESUMING":
            return
        with self._state_lock:
            context = self._resume_confirmed_context
            if (context is None or context[0] is not comm
                    or context[1:3] != (self._connection_generation, self._control_revision)
                    or context[3] is not getattr(comm, "_currentFile", None)
                    or self._resume_advance_pending):
                return
            self._resume_advance_pending = True

        def advance():
            more = False
            try:
                more = self._advance_confirmed_resume_queue(comm, None, context)
            finally:
                with self._state_lock:
                    self._resume_advance_pending = False
            if more:
                self._schedule_confirmed_resume_advance(comm)
        try:
            self._defer(advance)
        except Exception:
            with self._state_lock:
                self._resume_advance_pending = False
            raise

    def _advance_confirmed_resume_queue(self, comm, record, confirmed_context=None):
        """Reach core's resume marker after suppressed macros, without fake ACKs."""
        lock = getattr(comm, "_jobLock", None)
        pending = getattr(comm, "_job_queue", None)
        sending = getattr(comm, "_send_queue", None)
        advance = getattr(comm, "_continue_sending", None)
        if lock is None or pending is None or sending is None or not callable(advance):
            return
        with lock:
            current_file = getattr(comm, "_currentFile", None)
            for _ in range(64):
                with self._state_lock:
                    session = self._state.get("session") or {}
                    confirmed = (confirmed_context is not None
                                 and self._resume_confirmed_context is confirmed_context
                                 and confirmed_context[0] is comm
                                 and confirmed_context[1:3] == (self._connection_generation, self._control_revision)
                                 and confirmed_context[3] is current_file)
                    snapshot = (confirmed_context is None and record is not None
                                and session.get("printer_state") == record.get("printer_state") == "PRINTING"
                                and session.get("pause_phase") == record.get("pause_phase") == "none")
                    valid = (self._state.get("connected") and self._state.get("supported") and session.get("active")
                             and not {"pause", "cancel"}.intersection(self._priority_controls_sent)
                             and (confirmed or snapshot))
                if (not valid or self._rme_comm is not comm or self._printer.get_state_id() != "RESUMING"
                        or current_file is None or current_file is not getattr(comm, "_currentFile", None)
                        or current_file.done or getattr(comm, "job_on_hold", False)):
                    return
                before = pending.qsize()
                if sending.qsize() or not before:
                    return
                advance()
                if sending.qsize() or pending.qsize() >= before:
                    return
            # A long suppressed script must not fall back to the next poll.
            # Yield between bounded batches; each new worker rechecks context.
            return True

    def _advance_terminal_cancel_queue(self, comm, current_file, record):
        """Let core reach its marker after it drops suppressed cancel G-code.

        Core's _continue_sending stops after one discarded job command when
        no print is active. Once cancellation has marked the file done there
        may be no further job ACK to advance to the final marker. Never pop
        entries ourselves, clear another plugin's hold, or skip a real command.
        """
        lock = getattr(comm, "_jobLock", None)
        pending = getattr(comm, "_job_queue", None)
        sending = getattr(comm, "_send_queue", None)
        advance = getattr(comm, "_continue_sending", None)
        if lock is None or pending is None or sending is None or not callable(advance):
            return
        with lock:
            for _ in range(64):
                with self._state_lock:
                    session = self._state.get("session") or {}
                    valid = (self._state.get("connected") and self._state.get("supported")
                             and session.get("active")
                             and all(session.get(key) == record.get(key) for key in ("printer_state", "pause_phase")))
                if (not valid or self._rme_comm is not comm
                        or self._printer.get_state_id() != "CANCELLING"
                        or getattr(comm, "_currentFile", None) is not current_file
                        or not current_file.done):
                    return
                before = pending.qsize()
                if sending.qsize() or not before:
                    return
                advance()
                # A queued real command or marker now belongs to core's send
                # worker. If a foreign job hold prevented progress, leave it.
                if sending.qsize() or pending.qsize() >= before:
                    return

    @staticmethod
    def _valid_color(value):
        if not isinstance(value, str) or len(value) != 7 or value[0] != "#":
            return False
        return all(character in "0123456789abcdefABCDEF" for character in value[1:])

    @staticmethod
    def _valid_packed_brightness(value):
        return 0 <= value <= 0xFFFFFFFF and all(((value >> shift) & 0xFF) <= 100 for shift in (0, 8, 16, 24))

    def _expire_transient_workflow(self, now=None):
        """Retire unrefreshed status snapshots, never explicit workflows/faults."""
        now = time.time() if now is None else now
        with self._state_lock:
            deadline = (self._state.get("workflow") or {}).get("legacy_expires_at")
            if not deadline or now <= deadline:
                return
            self._state["workflow"] = None
        self._schedule_publish()

    def _keepalive_loop(self):
        """Renew the required RME lease without polling configuration state."""
        next_keepalive = 0.0
        while not self._stop.wait(2):
            self._expire_transient_workflow()
            with self._state_lock:
                active = self._state["session"].get("active")
                connected = self._state["connected"]
                supported = self._state.get("supported", False)
                recovery_required = bool(
                    self._state["firmware"].get("recovery_required")
                )
            # Acknowledged M998 and FILE transactions must not be interleaved
            # with periodic session, statistics, or filament requests.
            transfer_busy = bool(
                (self._uploader and self._uploader.busy)
                or (self._file_service and self._file_service.busy)
            )
            if supported and connected and not transfer_busy and not recovery_required:
                try:
                    if not self._print_job_active() and self._state["storage"].get("supported"):
                        if self._state["storage"].get("caps", {}).get("firmware_running") == 1 and not self._state["running_firmware"] and time.monotonic() > self._running_query_sent + 30:
                            self._running_query_sent = time.monotonic()
                            self._send_command("@RME FIRMWARE RUNNING")
                        identity_ready = self._state["storage"].get("caps", {}).get("firmware_running") != 1 or bool(self._state["running_firmware"])
                        if identity_ready and self._settings.get_boolean(["firmware_auto_check"]) and time.monotonic() >= self._release_check_after:
                            self._start_release_task()
                    self._sync_host_progress()
                    self._sync_tool_changes()
                    self._query_tune(periodic=True)
                    if time.monotonic() < next_keepalive:
                        continue
                    next_keepalive = time.monotonic() + 10
                    with self._state_lock:
                        review_id = (self._state.get("prompt") or {}).get("review_id")
                        check = self._serial_preview
                    if check:
                        self._poll_preflight(check)
                    elif review_id:
                        self._send_priority_services(["@RME REVIEW QUERY id=%d" % review_id], "tool_review")
                    if active:
                        self._send_session_command("@RME SESSION KEEPALIVE")
                    elif self._settings.get_boolean(["auto_open_session"]):
                        # QUERY and KEEPALIVE cannot reopen an expired lease.
                        # Recover during prints too; OPEN is a service frame,
                        # not a configuration batch or a motion command.
                        self._open_session()
                    else:
                        self._send_session_command("@RME SESSION QUERY")
                except Exception:
                    self._logger.debug("RME keepalive could not be queued", exc_info=True)
            if not transfer_busy and not recovery_required:
                if self._stats_supported is None:
                    self._defer(self._probe_stats)

    def _host_progress_ready(self):
        # is_printing() includes Starting on some OctoPrint paths. Require the
        # stable state so a forced progress frame cannot steal reset line N0.
        try:
            return str(self._printer.get_state_id() or "").upper() in {"PRINTING", "PAUSED"}
        except Exception:
            return False

    def _sync_tool_changes(self):
        try:
            context = self._object_context()
            result = dict(active=bool(context.get('active')), file=context.get('file'),
                          job_id=context.get('job_id'), total=None, completed=None, remaining=None)
            if context.get('active') and context.get('position') is not None:
                capacity = min(8, int(self._state.get('machine', {}).get('logical_tools') or 8))
                selections = self._startup_analysis.request(context['disk'], 'tool_changes', tool_changes.read_selections, capacity)
                if selections is not None:
                    mapping = self._state.get('toolmap') or {}
                    result.update(tool_changes.remaining(selections, context['position'],
                        mapping.get('mapping') if mapping.get('enabled') else None))
            with self._state_lock:
                if self._state.get('tool_changes') == result:
                    return
                self._state['tool_changes'] = result
            self._schedule_publish()
        except (OSError, ValueError, TypeError, AttributeError):
            # Optional display analysis must never hold or stop a print.
            return

    def _sync_host_progress(self):
        if self._selected_job_is_host_control_macro():
            return
        with self._state_lock:
            if self._state["machine"].get("host_progress") != 1 or not self._state["session"].get("active"):
                return
            if time.monotonic() < self._progress_pending_until:
                return
        if not self._host_progress_ready():
            return
        data = self._printer.get_current_data() or {}
        command = progress_command(data, self._printer.is_paused())
        if command is None:
            return
        with self._state_lock:
            stats = dict(self._state.get('tool_changes') or {})
            tool_changes_supported = self._state['machine'].get('host_tool_changes') == 1
        if tool_changes_supported:
            selected = (data.get('job') or {}).get('file') or {}
            left, total = stats.get('remaining'), stats.get('total')
            known = (stats.get('active') and selected.get('origin') == 'local'
                     and selected.get('path') == stats.get('file')
                     and type(left) is int and type(total) is int and 0 <= left <= total <= 200000)
            fields = ' tools_remaining=%d tools_total=%d' % (left, total) if known else ' tools_remaining=unknown tools_total=unknown'
            command = command.replace(' paused=', fields + ' paused=')
        with self._state_lock:
            now = time.monotonic()
            previous = self._progress_last_command
            pause_changed = previous is not None and previous.rsplit("paused=", 1)[-1] != command.rsplit("paused=", 1)[-1]
            # No need to stream identical estimates every two seconds. Keep
            # the firmware's 60s lease alive with a 20s heartbeat, and bound
            # changed estimates to 5s. Pause transitions remain immediate.
            interval = 20 if command == previous else 5
            if previous is not None and not pause_changed and now - self._progress_last_sent < interval:
                return
            # At most one outstanding frame; recover a lost reply after 10s.
            self._progress_pending_until = now + 10
            self._progress_last_command = command
            self._progress_last_sent = now
        try:
            self._send_priority_service(command, "progress")
        except Exception:
            with self._state_lock:
                self._progress_pending_until = 0.0
                self._progress_last_command = None
            raise

    def _query_tune(self, periodic=False):
        with self._state_lock:
            if self._state["machine"].get("tune") != 1:
                return
            now = time.monotonic()
            if self._tune_query_pending and now < self._tune_query_deadline:
                return
        if periodic:
            # Do not add configuration polling to startup/reset/recovery.
            state = str(self._printer.get_state_id() or "").upper()
            if state not in {"OPERATIONAL", "PRINTING", "PAUSED"}:
                return
        with self._state_lock:
            if periodic and time.monotonic() < self._tune_poll_after:
                return
            if self._state["machine"].get("tune") != 1 or (self._tune_query_pending and time.monotonic() < self._tune_query_deadline):
                return
            self._tune_query_pending = True
            self._tune_query_deadline = time.monotonic() + 10
            self._tune_poll_after = time.monotonic() + 2
            command = "@RME TUNE QUERY"
            if (periodic and self._state["machine"].get("tune_delta") == 1
                    and self._tune_sequence is not None and time.monotonic() < self._tune_full_after):
                command += " since=%d" % self._tune_sequence
        try:
            if periodic and self._state["session"].get("active") and self._state["machine"].get("live_controls") == 1:
                self._send_priority_service(command, "tune_query")
            else:
                self._send_command(command)
        except Exception:
            with self._state_lock:
                self._tune_query_pending = False
            raise

    def _set_print_override(self, data):
        if (self._uploader and self._uploader.busy) or (self._file_service and self._file_service.busy):
            raise RuntimeError("Print controls are unavailable during a transfer")
        with self._state_lock:
            if self._state["machine"].get("tune") != 1:
                raise ValueError("Firmware does not support synchronized print controls")
            if self._state.get("lock", {}).get("locked"):
                raise ValueError("Printer is locked")
            capacity = min(8, int(self._state["machine"].get("tool_capacity", 0)))
        kind = data.get("kind")
        raw = str(data.get("value", ""))
        xl_fan = kind in ("enclosure_min_pwm", "heater_fan_pwm")
        automatic = xl_fan and raw == "auto"
        if not automatic and not re.fullmatch(r"\d{1,3}", raw):
            raise ValueError("Override must be a whole number")
        value = 0 if automatic else int(raw)
        if xl_fan and value <= 100:
            # -1 is Auto, -2 is absent. Never send P3 to another machine:
            # e.g. CORE One assigns it a different fan.
            tune = self._state.get("tune", {})
            if (time.time() - tune.get("updated", 0) >= 15 or type(tune.get(kind)) is not int
                    or not -1 <= tune[kind] <= 255):
                raise ValueError("This printer does not report the requested XL fan")
            heater = kind == "heater_fan_pwm"
            if heater and (tune.get("chamber_heater") != 1 or
                           (not automatic and (tune.get("heater_held") or tune.get("heater_fault")))):
                raise ValueError("Active Heater unavailable; check the printer")
            command = "M106 P%d %s" % (9 if heater else 3, "R" if automatic else "S%d" % ((value * 255 + 50) // 100))
        elif kind == "speed" and 10 <= value <= 300:
            command = "M220 S%d" % value
        elif kind == "fan" and 0 <= value <= 100:
            if not 0 <= self._state.get("tune", {}).get("fan", -1) <= 255:
                raise ValueError("Firmware does not report synchronized fan state")
            command = "M106 S%d" % ((value * 255 + 50) // 100)
        elif kind == "dock_fan" and 0 <= value <= 100:
            if not 0 <= self._state.get("tune", {}).get("dock_fan", -1) <= 255:
                raise ValueError("Firmware does not report a dock fan")
            command = "M106 P6 S%d" % ((value * 255 + 50) // 100)
        elif kind == "flow" and 50 <= value <= 150:
            tool = str(data.get("tool", ""))
            if not re.fullmatch(r"\d", tool) or not 0 <= int(tool) < capacity:
                raise ValueError("Invalid physical tool slot")
            command = "M221 T%d P1 S%d" % (int(tool), value)
        elif kind == "stealth" and value in (0, 1):
            command = "M9150" if value else "M9140"
        elif kind == "auto_pa" and value in (0, 1, 2):
            if self._state.get("tune", {}).get("auto_pa") not in (0, 1, 2):
                raise ValueError("Firmware does not support Auto PA mode")
            command = "M976 W%d" % value
        elif kind == "pellet_ejection_entry_only" and value in (0, 1):
            if self._state.get("tune", {}).get(kind) not in (0, 1):
                raise ValueError("Firmware does not support INDX pellet-ejection settings")
            command = "@RME CLEANER SET entry_only=%d" % value
        elif kind in ("material_cooling", "print_filter", "post_filter") and value in (0, 1):
            if self._state.get("tune", {}).get(kind) not in (0, 1):
                raise ValueError("Firmware does not support this chamber setting")
            command = "@RME CHAMBER SET %s=%d" % (kind, value)
        elif kind == "light" and value in (0, 1, 2):
            if self._print_job_active() or self._state.get("tune", {}).get("printing") == 1:
                value = int(value > 0)
            command = "@RME LIGHT MODE value=%d" % value
        elif kind == "lcd" and value in (0, 1):
            if self._state.get("tune", {}).get("lcd", -1) < 0:
                raise ValueError("Firmware does not support independent LCD control")
            command = "@RME LIGHT LCD value=%d" % value
        elif kind in ("screen", "chamber", "status") and 0 <= value <= 100:
            if not self._print_job_active():
                raise ValueError("Temporary brightness requires an active print")
            if self._state.get("tune", {}).get(kind + "_print", -1) < 0:
                raise ValueError("Firmware does not support this lighting channel")
            command = "@RME LIGHT TEMP %s=%d" % (kind, value)
        else:
            raise ValueError("Invalid print override")
        # Discrete lighting clicks must not be rejected by the motion-tune throttle.
        if kind in ("light", "lcd", "screen", "chamber", "status", "material_cooling", "print_filter", "post_filter", "pellet_ejection_entry_only"):
            if self._transport_recovery_required() or not self._printer.is_operational():
                raise RuntimeError("Printer lighting transport is unavailable")
            self._send_priority_services([command, "@RME TUNE QUERY"], "lighting")
            return
        # One deliberate motion tuning change per second.
        with self._state_lock:
            now = time.monotonic()
            if now - self._tune_last_mutation < 1:
                raise ValueError("Wait a moment before changing another override")
            self._tune_last_mutation = now
        with self._state_lock:
            live = live_control_command(command, self._state)
        if live:
            self._send_priority_services([live, "@RME TUNE QUERY"], "control")
        else:
            self._send_command(command)

    def _print_job_active(self):
        """Return whether OctoPrint's job state owns the serial queue."""
        try:
            if self._printer.is_printing() or self._printer.is_paused():
                return True
        except Exception:
            pass
        # During Starting/Pausing/Resuming/Cancelling, is_printing() and
        # is_paused() can both briefly be false.  Configuration batches are
        # still forbidden: injecting one there corrupts OctoPrint's numbered
        # stream and can create an unrecoverable resend loop.
        try:
            state = str(self._printer.get_state_id() or "").upper()
        except Exception:
            state = ""
        return state in {
            "STARTING", "PRINTING", "PAUSING", "PAUSED", "RESUMING",
            "CANCELLING", "FINISHING",
        }

    def _require_print_idle(self, operation="This operation"):
        """Reject printer-storage and firmware work during an active print."""
        if self._print_job_active():
            raise UploadError("%s are unavailable while a print is active" % operation)

    def _printer_transfer_active(self):
        """Return whether a new print must yield to transfer/flash ownership."""
        with self._state_lock:
            firmware_status = self._state["firmware"].get("status")
            recovery_required = bool(
                self._state["firmware"].get("recovery_required")
            )
        return bool(
            self._native_upload_active
            or (self._uploader and self._uploader.busy)
            or (self._file_service and self._file_service.busy)
            or firmware_status in (
                "queued", "canceling", "starting", "uploading", "verifying",
                "flash_queued", "flashing", "restarting",
            )
            or recovery_required
        )

    def _stop_print_started_during_transfer(self):
        """Hold and cancel a print that raced an existing transfer or flash."""
        with self._state_lock:
            if self._transfer_conflict_cancel:
                return
            self._transfer_conflict_cancel = True
        try:
            self._printer.set_job_on_hold(True, blocking=False)
        except Exception:
            self._logger.debug("Could not hold conflicting print before cancel", exc_info=True)
        self._logger.warning(
            "Canceling print start because an RME file/firmware operation is active"
        )
        try:
            self._printer.cancel_print(tags={"plugin:rme_compatibility", "rme:transfer_conflict"})
        except TypeError:
            self._printer.cancel_print()
        except Exception:
            self._logger.exception("Could not cancel print conflicting with active transfer")

    def _release_transfer_conflict_hold(self):
        """Release a pre-start hold after firmware proves no handoff exists."""
        try:
            self._printer.set_job_on_hold(False, blocking=False)
        except Exception:
            self._logger.debug("Could not release stale transfer-conflict hold", exc_info=True)

    def _probe_stats(self):
        """Probe statistics support only while the serial job queue is idle."""
        if self._print_job_active():
            return
        with self._state_lock:
            connected = self._state.get("connected")
            supported = self._state.get("supported")
            should_probe = bool(
                connected and supported and self._stats_supported is None
                and not self._stats_probe_sent
            )
            if should_probe:
                self._stats_probe_sent = True
        if should_probe:
            self._send_command("@RME STATS QUERY")

    def _refresh_stats_snapshot(self):
        """Refresh supported statistics at a lifecycle boundary, never on a timer."""
        if self._print_job_active():
            return
        with self._state_lock:
            connected = self._state.get("connected")
            supported = self._state.get("supported")
        if connected and supported and self._stats_supported is True:
            self._send_command("@RME STATS QUERY")
        elif self._stats_supported is None:
            self._probe_stats()

    def _validate_material_mapping(self, mapping, enabled):
        with self._state_lock:
            prompt = self._toolmap_review_prompt or self._state.get("prompt") or {}
            requirements = copy.deepcopy(prompt.get("requirements") or [])
            loaded = copy.deepcopy(self._state.get("loaded_filaments") or [])
        if prompt.get("kind") == "toolmap" and not requirements and enabled and any(
            int(key) != int(value) for key, value in mapping.items()
        ):
            raise ValueError("Slicer material metadata is unavailable; cannot verify a new mapping")
        validate(requirements, loaded, mapping, enabled)

    def _apply_toolmap(self, mapping, enabled, release_hold=False, fallbacks=None):
        if self._serial_preview:
            raise ValueError("Complete printer checks before changing mapping")
        machine = self._state.get("machine", {})
        count = int(machine.get("logical_tools", 0))
        normalized = {int(key): int(value) for key, value in mapping.items()}
        if count and (
            set(normalized.keys()) != set(range(count))
            or any(value >= count for value in normalized.values())
        ):
            raise ValueError("A mapping for every discovered logical tool is required")
        commands = toolmap_commands(normalized, enabled)
        self._validate_material_mapping(normalized, enabled)
        with self._state_lock:
            prompt = copy.deepcopy(self._toolmap_review_prompt or self._state.get("prompt") or {})
            loaded = copy.deepcopy(self._state.get("loaded_filaments") or [])
        if release_hold and prompt.get("review_id") and prompt.get("native_state") != "editing":
            raise ValueError("Printer review is not ready; close the other printer dialog and wait for review to open")
        if release_hold and prompt.get("spooljoin_review"):
            if fallbacks is None:
                raise ValueError("Confirm per-print fallback selections, even when none are needed")
            commands += fallback_commands(prompt.get("requirements") or [], loaded,
                                          normalized, enabled, fallbacks, count)
        # NFV's logical slicer slots must be checked against the selected
        # physical tool before its first-command validation gate is released.
        self._configure_validator_mapping(normalized if enabled else {})
        self._send_commands(commands)
        if release_hold:
            if prompt.get("review_id"):
                self._send_commands(["@RME REVIEW SUBMIT id=%d" % prompt["review_id"]])
            else:
                if not self._start_approved_serial_job():
                    return
                self._release_toolmap_hold()
                self._save_toolmap_defaults_later(normalized, enabled)
        else:
            self._save_toolmap_defaults_later(normalized, enabled)

    def _handle_print_started(self, payload):
        """Backstop older connectors and enrich the pre-start prompt payload."""
        self._prepare_toolmap_prompt(payload, reuse_preflight=True)

    def _start_approved_serial_job(self):
        # Only after the matching firmware commit (or validated legacy review),
        # and before releasing the host hold. M75 establishes the serial UI
        # without picking a tool, heating, moving, or bypassing the review.
        with self._state_lock:
            if not self._toolmap_hold_active:
                return False
        if self._preflight_gate_started and self._toolmap_hold_active:
            with self._state_lock:
                if not self._preflight_gate_started or not self._toolmap_hold_active:
                    return False
                prompt = self._toolmap_review_prompt or self._state.get("prompt") or {}
                review_id = prompt.get("review_id")
                start_token = self._preflight_start_token
                if self._toolmap_validating:
                    return False
                self._toolmap_validating = True
                self._toolmap_review_prompt = prompt
                if (self._state.get("prompt") or {}).get("kind") == "toolmap":
                    self._state["prompt"] = None
                self._state["startup"] = dict(phase="validating", message="Validating nozzle and filament…")
                prepare = self._state.get("session", {}).get("serial_prepare") == 1
                preparation_id = (prompt.get("preflight_id") or review_id or (uuid.uuid4().int & 0xffffffff) or 1) if prepare else None
                self._startup_preparation_id = preparation_id
            self._schedule_publish()
            def current_start():
                # Cancellation events may lag the connector state. A delayed
                # validator/ACK must not resume this job or cancel its successor.
                with self._state_lock:
                    return (self._toolmap_hold_active
                            and start_token == self._preflight_start_token
                            and self._toolmap_validating
                            and getattr(self._printer, "get_state_id", lambda: "STARTING")() not in (
                                "CANCELLING", "FINISHING", "OPERATIONAL", "CLOSED", "ERROR"))

            def cancel_current_start():
                if current_start():
                    self._printer.cancel_print()
            if not current_start():
                return False
            # PREPARE displays a protected serial screen without starting the
            # print timer or its inactivity timeout. Older firmware keeps the
            # host gate but cannot provide this new validation-wait screen.
            if prepare:
                if not self._startup_exchange("PREPARE", preparation_id):
                    cancel_current_start()
                    return False
            if not current_start():
                return False
            plugins = getattr(getattr(self, "_plugin_manager", None), "plugins", {})
            info = plugins.get("Nozzle_Filament_Validator") or plugins.get("nozzle_filament_validator")
            validator = getattr(getattr(info, "implementation", None), "validate_file_for_start", None)
            if callable(validator):
                selected = self._preflight_selected_file()
                path = selected.get("path") or selected.get("name")
                if selected.get("origin") != "local" or not path:
                    raise RuntimeError("Cannot resolve confirmed file for nozzle/filament validation")
                disk = self._file_manager.path_on_disk("local", path)
                self._logger.info("RME mapping approved; validating nozzle and filament before serial start")
                if not validator(disk):
                    self._logger.warning("RME startup blocked by nozzle/filament validation")
                    cancel_current_start()
                    return False
            # Validation can show an operator prompt. A cancellation or another
            # job during that wait must never send M75 or release its hold.
            with self._state_lock:
                current = self._toolmap_review_prompt or self._state.get("prompt") or {}
                if (not current_start()
                        or current.get("review_id") != review_id):
                    return False
            if prepare:
                if not self._startup_exchange("RELEASE", preparation_id):
                    cancel_current_start()
                    return False
                with self._state_lock:
                    if not current_start():
                        return False
                    self._startup_preparation_id = None
            if not current_start():
                return False
            self._send_commands(["M75"])
            return current_start()
        return True

    def _startup_exchange(self, action, job_id):
        with self._state_lock:
            self._startup_request = (job_id, action)
            self._startup_reply = None
            self._startup_reply_ready.clear()
            prompt = self._toolmap_review_prompt or {}
            checked = action == "PREPARE" and prompt.get("preflight_id") == job_id
        self._send_priority_services(["@RME SESSION %s id=%d%s" % (
            action, job_id, " checked=1" if checked else "")], "startup")
        if not self._startup_reply_ready.wait(5):
            self._logger.error("RME startup %s was not acknowledged; keeping job blocked", action)
            return False
        with self._state_lock:
            return self._startup_request == (job_id, action) and self._startup_reply is True

    def _save_toolmap_defaults_later(self, mapping, enabled):
        with self._state_lock:
            self._toolmap_defaults_generation += 1
            generation = self._toolmap_defaults_generation
        values = {str(k): v for k, v in mapping.items()}
        def save():
            try:
                with self._toolmap_defaults_lock:
                    if generation != self._toolmap_defaults_generation:
                        return
                    self._settings.set(["default_toolmap"], values)
                    self._settings.set_boolean(["default_toolmap_enabled"], enabled)
                    self._settings.save()
            except Exception:
                self._logger.exception("Could not save approved mapping defaults")
        self._defer(save)

    def _warm_startup_analysis(self, file_info):
        """File selection may warm optional results, but never holds a print."""
        try:
            path = file_info.get("path") or file_info.get("name")
            if not self._state.get("supported") or file_info.get("origin") != "local" or not str(path).lower().endswith((".gcode", ".gco")):
                return
            disk = self._file_manager.path_on_disk("local", path)
            machine = self._state.get("machine") or {}
            self._startup_analysis.request(disk, 'tool_changes', tool_changes.read_selections,
                min(8, int(machine.get('logical_tools') or 8)))
            if machine.get("mesh_area") == 1:
                self._startup_analysis.request(disk, "mesh", analyze_mesh_area, float(machine["x_max"]), float(machine["y_max"]))
            octopod = getattr(getattr(self, "_plugin_manager", None), "plugins", {}).get("octopod")
            if octopod and octopod.enabled:
                self._startup_analysis.request(disk, "end", analyze_end_move)
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            self._logger.debug("Optional selected-file analysis unavailable", exc_info=True)

    def _install_octopod_helper_filter(self):
        from .octopod_notifications import install
        info = getattr(self._plugin_manager, "plugins", {}).get("octopod")
        if info and getattr(info, "enabled", True):
            install(info.implementation)

    def _prepare_completion_move(self):
        with self._state_lock:
            self._completion_move = None
            supported = self._state.get("supported", False)
        if not supported:
            return
        try:
            info = self._plugin_manager.plugins.get("octopod")
            if not info or not info.enabled:
                return
            file_info = self._preflight_selected_file()
            path = file_info.get("path") or file_info.get("name")
            if file_info.get("origin") != "local" or not str(path).lower().endswith((".gcode", ".gco")):
                return
            target = self._startup_analysis.request(self._file_manager.path_on_disk("local", path), "end", analyze_end_move)
            with self._state_lock:
                self._completion_move = target
            if target:
                self._completion_snapshot.arm(self._plugin_manager, self._printer, self._logger)
            self._logger.info("RME automatic completion snapshot: %s", target or "analysis not ready or no unambiguous final bed move; startup will not wait")
        except (OSError, UnicodeError, KeyError, TypeError, ValueError, AttributeError):
            self._logger.debug("RME automatic completion snapshot analysis unavailable", exc_info=True)

    def _prepare_chamber_job(self):
        with self._state_lock:
            self._chamber_job_command = None
            supported = self._state.get("supported") and "material_cooling" in self._state.get("tune", {})
        if not supported or not self._selected_job_has_executable_gcode():
            return
        permitted = False
        try:
            info = self._preflight_selected_file()
            path = info.get("path") or info.get("name")
            if info.get("origin") == "local" and str(path).lower().endswith((".gcode", ".gco")):
                requirements = read_requirements(self._file_manager.path_on_disk("local", path), 8, include_unknown=True)
                permitted = bool(requirements) and all(
                    str(row.get("material", "")).strip().upper() in {"PLA", "PETG", "PET", "FLEX", "TPU", "TPE"}
                    for row in requirements
                )
        except (OSError, UnicodeError, KeyError, TypeError, ValueError, AttributeError):
            self._logger.debug("Chamber job metadata unavailable; suppressing normal cooling", exc_info=True)
        with self._state_lock:
            self._chamber_job_command = "@RME CHAMBER JOB allow_cooling=%d" % int(permitted)

    def _prepare_mesh_area(self):
        # Analyze once at preflight, not in the serial send/receive hooks.
        with self._state_lock:
            self._mesh_area_command = None
            machine = dict(self._state.get("machine", {}))
            supported = self._state.get("supported", False)
        if not supported or machine.get("mesh_area") != 1:
            return
        try:
            file_info = self._preflight_selected_file()
            path = file_info.get("path") or file_info.get("name")
            if file_info.get("origin") != "local" or not str(path).lower().endswith((".gcode", ".gco")):
                return
            command = self._startup_analysis.request(
                self._file_manager.path_on_disk("local", path), "mesh", analyze_mesh_area,
                float(machine["x_max"]), float(machine["y_max"]))
            with self._state_lock:
                self._mesh_area_command = command
            self._logger.info("RME adaptive mesh: %s", command or "using slicer bounds (analysis not ready or geometry not safely analyzable)")
        except (OSError, UnicodeError, KeyError, TypeError, ValueError, AttributeError):
            self._logger.debug("RME mesh analysis unavailable; keeping slicer bounds", exc_info=True)

    def _startup_file_info(self, comm_instance):
        """Use the connector's selected file at its synchronous start boundary.

        The UI state monitor is asynchronous and can still describe the prior
        job while Continuous Print is starting its next control/print file.
        Never skip validation based on that stale file's contents.
        """
        current = getattr(comm_instance, "_currentFile", None)
        try:
            filename = current.getFilename()
            origin = current.getFileLocation()
            if isinstance(filename, str) and filename and host_compat.is_printer_file(origin):
                return {"origin": host_compat.printer_file_origin(), "path": filename, "name": os.path.basename(filename)}
            if isinstance(filename, str) and filename and origin == "local":
                try:
                    path = self._file_manager.path_in_storage(origin, filename)
                    if isinstance(path, str) and path:
                        return {"origin": origin, "path": path, "name": os.path.basename(path)}
                except Exception:
                    self._logger.debug("Could not resolve connector preflight file", exc_info=True)
                # Never fall back to a stale opted-out UI file if a known
                # connector file could not be resolved. Retain the safe gate.
                return {"origin": origin, "path": filename, "unresolved": True}
        except (AttributeError, TypeError, ValueError, OSError):
            pass
        return None

    def _preflight_selected_file(self):
        with self._state_lock:
            if self._preflight_file_info is not None:
                return dict(self._preflight_file_info)
        return ((self._printer.get_current_data() or {}).get("job") or {}).get("file") or {}

    def _loaded_material_repair_commands(self):
        """Migrate legacy loaded profiles using exact provider metadata.

        This is capability-gated and only used at the held startup boundary.
        Firmware atomically checks if_profile before persisting the family;
        stale observations cannot relabel another spool or an active job.
        """
        with self._state_lock:
            if self._state.get("session", {}).get("material_repair") != 1:
                return []
            rows = copy.deepcopy(self._state.get("loaded_filaments") or [])
            provider = self._state.get("spoolmanager") or {}
            records = copy.deepcopy((provider.get("assigned_profiles") or [])
                                    + (provider.get("published") or [])
                                    + (provider.get("inventory") or []))
        commands = []
        for row in rows:
            profile = row.get("firmware_profile") or row.get("profile")
            reported = row.get("firmware_reported_material", row.get("firmware_material"))
            family = row.get("provider_material")
            if not family:
                # Upgrade caches predate provider_material. Resolve the exact
                # identity again, including an eighth ad-hoc spool which was
                # absent from the seven published menu presets.
                candidates = set()
                for item in records:
                    aliases = {item.get("alias")}
                    try:
                        alias = spool_alias(item.get("material"), item["database_id"])
                        aliases.update((alias, spool_alias(item.get("material"), item["database_id"], {alias})))
                    except (KeyError, TypeError, ValueError):
                        pass
                    if profile in aliases and item.get("material"):
                        candidates.add((item.get("database_id"), item["material"]))
                if len(candidates) == 1:
                    family = next(iter(candidates))[1]
            base = self._firmware_filament_base(family)
            tool = row.get("tool")
            if (type(tool) is int and 0 <= tool < 8 and base != "none"
                    and reported in (None, "", profile) and reported != base
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,7}", str(profile or ""))):
                commands.append("@RME FILAMENT ASSIGN tool=%d if_profile=%s material=%s" % (tool, profile, base))
        return commands

    def _selected_job_is_host_control_macro(self):
        """Recognize inert Continuous Print helpers, not mapping opt-out prints.

        Their @pause belongs to OctoPrint's queue state machine. There is no
        firmware job to pause, resume, cancel, or publish print progress for.
        Never suppress controls while firmware reports a real active job.
        """
        with self._state_lock:
            if str(self._state.get("session", {}).get("printer_state", "")).upper() not in {"IDLE", "FINISHED", "STOPPED"}:
                return False
        try:
            selected = ((self._printer.get_current_data() or {}).get("job") or {}).get("file") or {}
            path = str(selected.get("path") or "").replace("\\", "/")
            if selected.get("origin") != "local" or not re.fullmatch(
                    r"ContinuousPrint/tmp/continuousprint_(?:start|finish|end|cancel)_print\.gcode", path):
                return False
            with open(self._file_manager.path_on_disk("local", path), "r", encoding="utf-8-sig") as stream:
                text = stream.read(65537)
            if len(text) > 65536:
                return False
            for raw in text.splitlines():
                code = raw.partition(";")[0].strip().upper()
                if code and code not in {"@PAUSE", "M77"}:
                    return False
            return True
        except (OSError, UnicodeError, AttributeError, TypeError):
            return False

    def _selected_job_has_executable_gcode(self, *, honor_mapping_optout=True):
        """Return false only when the selected text job is provably inert.

        Continuous Print uses small, comment-only ``*.gcode`` control jobs to
        advance its state machine.  OctoPrint still renders
        ``beforePrintStarted`` for those files, but they must not acquire the
        multi-tool mapping hold.  A leading standalone
        ``; skip-rme-toolmapping`` (or legacy-friendly ``spoolmapping`` alias)
        also explicitly opts an executable job out. Continuous Print may put
        the marker after its lifecycle-only ``M77`` / ``@pause`` prelude, but
        a marker after motion, extrusion, or other print G-code is ignored.
        Unknown, inaccessible, and binary jobs stay gated: skipping is safe
        only after inspecting text.
        """
        try:
            file_info = self._preflight_selected_file()
            if file_info.get("unresolved"):
                return True
            origin = file_info.get("origin")
            path = file_info.get("path") or file_info.get("name")
            if not origin or not path:
                return True
            if not str(path).lower().endswith((".gcode", ".gco")):
                return True
            local_path = self._file_manager.path_on_disk(origin, path)
            safe_control_prelude = {"M77", "@PAUSE"}
            saw_control_command = False
            with open(local_path, "r", encoding="utf-8-sig", errors="replace") as job_file:
                for raw_line in job_file:
                    code, separator, comment = raw_line.partition(";")
                    if honor_mapping_optout and not code.strip() and separator and comment.strip().lower() in {
                        "skip-rme-toolmapping", "skip-rme-spoolmapping",
                    }:
                        self._logger.info(
                            "Skipping tool mapping for opted-out G-code %s", path
                        )
                        return False
                    line = code.strip()
                    if not line or (line.startswith("(") and line.endswith(")")):
                        continue
                    command = line.split(None, 1)[0].upper()
                    if command in safe_control_prelude:
                        saw_control_command = True
                        continue
                    # Any non-comment content is treated as executable.  This
                    # intentionally favors an unnecessary prompt over letting
                    # an unfamiliar command bypass tool mapping.
                    return True
            if saw_control_command:
                return True
            self._logger.info(
                "Skipping tool mapping for inert control G-code %s", path
            )
            return False
        except Exception:
            self._logger.debug(
                "Could not inspect selected job for tool-map preflight",
                exc_info=True,
            )
            return True

    def _prepare_toolmap_prompt(
        self, payload=None, record_preflight=False, reuse_preflight=False
    ):
        # The synchronous script and asynchronous PrintStarted callback may
        # arrive together. Only one may acquire the host hold/create a review.
        with self._toolmap_prepare_lock:
            return self._prepare_toolmap_prompt_serialized(payload, record_preflight, reuse_preflight)

    def _prepare_toolmap_prompt_serialized(
        self, payload=None, record_preflight=False, reuse_preflight=False
    ):
        """Hold local jobs through firmware checks and, if needed, mapping."""
        with self._state_lock:
            supported = self._state["supported"]
            count = int(self._state.get("machine", {}).get("logical_tools", 0))
            current_toolmap = copy.deepcopy(self._state.get("toolmap") or {})
            preflight_started = self._preflight_gate_started
            preflight_decision = self._toolmap_preflight_decision
            completed = self._toolmap_review_completed
            checks = self._state.get("session", {}).get("preflight") == 1
        if not supported or (count <= 1 and not checks):
            return
        count = max(1, count)
        if reuse_preflight and completed:
            return

        # ``beforePrintStarted`` is the authoritative synchronous boundary.
        # By the time OctoPrint dispatches PrintStarted asynchronously, another
        # plugin may have replaced or cleared the selected control job. Reuse
        # the inspected decision instead of conservatively turning an explicit
        # opt-out (or inert Continuous Print helper) back into a mapping hold.
        mapping_optout = False
        if reuse_preflight and preflight_started and preflight_decision is not None:
            has_executable_gcode = preflight_decision
        else:
            has_executable_gcode = self._selected_job_has_executable_gcode()
            if checks:
                if self._selected_job_is_host_control_macro():
                    has_executable_gcode = False
                elif not has_executable_gcode:
                    # A mapping opt-out cannot opt an actual print out of
                    # hardware compatibility and purge bucket checks.
                    mapping_optout = True
                    has_executable_gcode = self._selected_job_has_executable_gcode(honor_mapping_optout=False)
            if record_preflight:
                with self._state_lock:
                    self._toolmap_preflight_decision = has_executable_gcode
        if not has_executable_gcode:
            return
        configured = current_toolmap.get("mapping") or self._settings.get(
            ["default_toolmap"], merged=True
        ) or {}
        mapping = {int(key): int(value) for key, value in configured.items()}
        assigned = [value for value in mapping.values() if value != 255]
        if set(mapping.keys()) != set(range(count)) or any(value < 0 or value >= count for value in assigned) or len(set(assigned)) != len(assigned):
            mapping = {index: index for index in range(count)}
        else:
            remaining = set(range(count)) - set(assigned)
            for logical in range(count):
                if mapping[logical] == 255:
                    destination = logical if logical in remaining else min(remaining)
                    mapping[logical] = destination
                    remaining.remove(destination)
        spooljoin_review = self._state.get("spooljoin", {}).get("supported") is True
        show_mapping = count > 1 and not mapping_optout and (
            self._settings.get_boolean(["prompt_toolmap_on_print"]) or spooljoin_review)
        if show_mapping or checks:
            with self._state_lock:
                existing = self._state.get("prompt") or {}
                already_held = self._toolmap_hold_active
            if already_held:
                if payload and payload.get("name") and existing.get("kind") == "toolmap":
                    with self._state_lock:
                        self._state["prompt"]["filename"] = payload["name"]
                    self._defer(self._persist_and_publish)
                return
            held = self._printer.set_job_on_hold(True, blocking=True)
            if not held:
                self._logger.error("Could not hold print for RME tool mapping")
                return
            with self._state_lock:
                self._toolmap_hold_active = True
            timeout = max(0, min(86400, int(
                self._settings.get_int(["toolmap_timeout_seconds"]) or 0
            )))
            now = int(time.time())
            requirements = []
            file_info = {}
            try:
                file_info = self._preflight_selected_file()
                path = file_info.get("path") or file_info.get("name")
                if path and str(path).lower().endswith((".gcode", ".gco")):
                    requirements = read_requirements(
                        self._file_manager.path_on_disk(file_info.get("origin"), path), count)
            except (OSError, AttributeError, TypeError, ValueError):
                self._logger.info("Slicer material/color metadata unavailable for mapping")
            if checks:
                try:
                    path = file_info.get("path") or file_info.get("name")
                    if not path or file_info.get("origin") != "local":
                        raise ValueError("The selected local print file could not be identified")
                    disk = self._file_manager.path_on_disk("local", path)
                    preview = serial_preview.read_preview(disk, count, requirements)
                except (OSError, AttributeError, TypeError, ValueError) as exc:
                    self._fail_preflight("Cannot check selected G-code: %s" % exc)
                    return
            with self._state_lock:
                if not self._toolmap_hold_active:
                    return
                skip_mapping = recent_mapping_valid(file_info, now, requirements,
                    self._state.get("loaded_filaments") or [], mapping, bool(current_toolmap.get("enabled")))
                self._toolmap_hold_active = True
                self._state["prompt"] = {
                    "kind": "toolmap",
                    "job_id": uuid.uuid4().hex,
                    "spooljoin_review": spooljoin_review,
                    "skip_mapping": skip_mapping and spooljoin_review,
                    "requirements": requirements,
                    "recommendation": recommend(requirements, self._state.get("loaded_filaments") or [], count),
                    "message": "Choose the physical tool for each logical tool before printing",
                    "mapping": mapping,
                    "enabled": bool(current_toolmap.get("enabled")),
                    "count": count,
                    "filename": (payload or {}).get("name"),
                    "updated": now,
                    "timeout_seconds": timeout,
                    "deadline": now + timeout if timeout and not spooljoin_review else None,
                    "timer_paused": spooljoin_review,
                    "remaining_seconds": timeout if timeout else None,
                }
                self._toolmap_review_prompt = self._state["prompt"]
                if checks:
                    job_id = (uuid.uuid4().int & 0x7fffffff) or 1
                    self._toolmap_review_prompt["preflight_id"] = job_id
                    self._toolmap_review_prompt["deadline"] = None
                    prompt = serial_preview.prompt(dict(id=job_id, state="loading"))
                    self._serial_preview = dict(
                        id=job_id, preview=preview, prompt=prompt, begun=False, sent=None, retries=0,
                        show_mapping=show_mapping, apply_default=count > 1 and not mapping_optout,
                        native_mapping=show_mapping and self._can_open_native_review(requirements))
                    check = self._serial_preview
                    check["counting"] = (self._state["session"].get("wastebin") == 1
                                         and preview["changes"] is None and count > 1)
                    self._state["prompt"] = prompt
            if checks:
                if check["counting"]:
                    self._defer(self._count_preview_changes, check, disk, count)
                else:
                    self._poll_preflight(check)
                self._defer(self._persist_and_publish)
                return
            self._start_toolmap_timeout()
            self._start_native_tool_review()
            self._defer(self._persist_and_publish)
        else:
            self._apply_toolmap(
                mapping, self._settings.get_boolean(["default_toolmap_enabled"])
            )

    def _release_toolmap_hold(self, native_complete=False):
        with self._state_lock:
            preparation_id = self._startup_preparation_id
            self._startup_preparation_id = None
            self._toolmap_validating = False
            self._state["startup"] = None
            startup_holds = list(self._startup_boundary_holds.values())
            self._startup_boundary_holds.clear()
            prompt = self._state.get("prompt")
            review_id = (self._toolmap_review_prompt or prompt or {}).get("review_id")
            preflight_id = (self._toolmap_review_prompt or prompt or {}).get("preflight_id")
            self._serial_preview = None
            self._toolmap_review_prompt = None
            self._toolmap_review_begin_pending = None
            was_toolmap = prompt and prompt.get("kind") in ("toolmap", "preflight")
            if was_toolmap:
                self._state["prompt"] = None
            held = self._toolmap_hold_active
            if held:
                self._toolmap_review_completed = True
            self._toolmap_hold_active = False
            self._toolmap_timer_generation += 1
        for owner in startup_holds:
            try:
                owner.set_job_on_hold(False)
            except Exception:
                # Each ticket owns a separate counted hold. A closing owner
                # must not prevent cleanup of the other tickets or review.
                self._logger.warning("Could not release a startup boundary hold; continuing cancellation cleanup", exc_info=True)
        if held:
            try:
                if preparation_id and not native_complete and self._state.get("connected"):
                    try:
                        self._send_priority_services(["@RME SESSION ABORT id=%d" % preparation_id], "startup")
                    except Exception:
                        self._logger.warning("Could not send startup abort during cancellation; releasing the host review hold", exc_info=True)
                if preflight_id and not native_complete and self._state.get("connected"):
                    try:
                        self._send_priority_service("@RME PREFLIGHT CANCEL id=%d" % preflight_id, "preflight")
                    except Exception:
                        self._logger.debug("Could not cancel serial preview", exc_info=True)
                if review_id and not native_complete and self._state.get("connected"):
                    try:
                        self._send_priority_services(["@RME REVIEW CANCEL id=%d" % review_id], "tool_review")
                    except Exception:
                        # A disconnected/closing transport must not leave
                        # OctoPrint's cancelled job held forever. The firmware
                        # independently cancels on lease loss.
                        self._logger.debug("Could not close native review during cancellation", exc_info=True)
            finally:
                try:
                    self._printer.set_job_on_hold(False)
                finally:
                    self._persist_and_publish()
        elif was_toolmap:
            self._persist_and_publish()

    def _can_open_native_review(self, requirements):
        # Don't defer hardware checks to a mapper we cannot populate.
        return bool(self._state.get("session", {}).get("tool_review") and requirements
                    and all(re.fullmatch(r"[A-Za-z0-9_+.-]{1,7}", str(row.get("material", "")))
                            for row in requirements))

    def _count_preview_changes(self, check, path, count):
        try:
            selections = self._startup_analysis.wait_for_tool_index(path, tool_changes.read_selections, count)
            if selections is None:
                raise ValueError("Could not index tool changes for purge bucket checks")
            total = tool_changes.remaining(selections, 0)["total"]
            # The header may only contain the initial pickup. Include tools
            # first selected later in the file when checking nozzle hardware.
            selected = sum(1 << tool for tool in {tool for _, tool in selections})
            with self._state_lock:
                if self._serial_preview is not check or not self._toolmap_hold_active:
                    return
                check["preview"]["used"] |= selected
                check["preview"]["changes"] = min(total, 65535)
                check["counting"] = False
            self._poll_preflight(check)
        except Exception as exc:
            self._fail_preflight(str(exc), check["id"])

    def _poll_preflight(self, check):
        with self._state_lock:
            if (not check or check.get("failed") or check.get("counting")
                    or self._serial_preview is not check or not self._toolmap_hold_active):
                return
            begun = check["begun"]
            job_id = check["id"]
            check["retries"] = check.get("retries", 0) + 1
            timed_out = check["retries"] > 6
        if timed_out:
            self._fail_preflight("No response to printer checks. Check the connection before restarting the print.", job_id)
            return
        if begun:
            self._send_priority_service("@RME PREFLIGHT QUERY id=%d" % job_id, "preflight")
        else:
            # A lost BEGIN can be replayed without replacing LCD decisions.
            self._send_commands([serial_preview.begin(check["preview"], job_id, check["native_mapping"])])

    def _respond_preflight(self, data):
        with self._state_lock:
            check = self._serial_preview
            action = data["action"]
            if (not check or check.get("failed") or not self._toolmap_hold_active or data["id"] != check["id"]
                    or data["stage"] != check["prompt"]["stage"]
                    or action not in check["prompt"]["actions"]):
                raise ValueError("That printer check has already changed. Refresh the prompt.")
            command = "@RME PREFLIGHT RESPOND id=%d stage=%s action=%s" % (
                check["id"], check["prompt"]["stage"], action)
        # Also works while M1986 is waiting in the printer's idle loop.
        self._send_priority_service(command, "preflight")

    def _fail_preflight(self, reason, job_id=None):
        with self._state_lock:
            prompt = self._toolmap_review_prompt or {}
            if not self._toolmap_hold_active or (job_id and prompt.get("preflight_id") != job_id):
                return
            self._state["errors"].append({"message": reason, "time": int(time.time())})
            del self._state["errors"][:-10]
            self._preflight_cancelled_token = self._preflight_start_token
            if self._serial_preview:
                self._serial_preview["failed"] = True
            if prompt:
                prompt["failed"] = True
            token = self._preflight_start_token
        self._logger.error("RME print preflight stopped: %s", reason)
        self._schedule_publish()
        # Normal PrintCancelling/Cancelled cleanup releases the hold. Never
        # release a failed check into a still-running G-code sender.
        def cancel_failed_job():
            with self._state_lock:
                if not self._toolmap_hold_active or token != self._preflight_start_token:
                    return
            self._printer.cancel_print()
        self._defer(cancel_failed_job)

    def _handle_preflight(self, record):
        job_id = record.get("id")
        state = record.get("state")
        commands = None
        failure = None
        with self._state_lock:
            check = self._serial_preview
            pending = self._toolmap_review_prompt or {}
            if not self._toolmap_hold_active or pending.get("failed") or job_id != pending.get("preflight_id"):
                return
            # Web SUBMIT asks firmware to check the selected physical tools.
            # LCD submissions already ran the native tool confirmation.
            if (not check and job_id and pending.get("review_id") == job_id
                    and state in ("mapped_warning", "mapped_fatal")
                    and pending.get("native_state") in ("editing", "checking")):
                self._toolmap_timer_generation += 1
                pending["deadline"] = None
                self._serial_preview = check = dict(id=job_id, begun=True, mapped=True, show_mapping=True)
            if not check or job_id != check["id"] or check.get("failed"):
                return
            check["retries"] = 0
            if record["record"] == "preflight_error":
                code = record.get("code")
                if code == "printer_busy" and not check["begun"]:
                    check["prompt"]["message"] = "Printer busy. Finish the open printer dialog or cancel the print."
                else:
                    failure = "Printer could not check the print file: %s" % code
            elif state == "cancelled":
                failure = "Print cancelled during printer checks"
            elif state == "ready":
                self._serial_preview = None
                self._state["prompt"] = pending if check["show_mapping"] else None
                if pending["timeout_seconds"] and not pending["timer_paused"]:
                    pending["deadline"] = int(time.time()) + pending["timeout_seconds"]
            elif state in serial_preview.ACTIONS:
                if state.startswith("mapped_") != bool(check.get("mapped")):
                    return
                check["begun"] = True
                check["prompt"] = self._state["prompt"] = serial_preview.prompt(record)
                if state == "loading":
                    now = time.monotonic()
                    # A duplicate BEGIN may have overtaken an in-flight batch.
                    if check["sent"] is None or now - check["sent"] >= 5:
                        commands = serial_preview.lines(check["preview"], job_id, int(record["next"]))
                        check["sent"] = now
            else:
                failure = "Unknown printer check: %s" % state
        if failure:
            self._fail_preflight(failure, job_id)
            return
        if commands:
            self._send_commands(commands)
        if state == "ready":
            if check.get("mapped"):
                # Keep the counted hold until the reviewed revision commits.
                pass
            elif check["show_mapping"]:
                self._start_toolmap_timeout()
                self._start_native_tool_review()
            else:
                if check["apply_default"]:
                    self._apply_toolmap(pending["mapping"], self._settings.get_boolean(["default_toolmap_enabled"]))
                if self._start_approved_serial_job():
                    self._release_toolmap_hold(native_complete=True)
        self._persist_and_publish()

    def _start_native_tool_review(self):
        """Feature-detected LCD review; legacy firmware retains the host gate."""
        with self._state_lock:
            if not self._toolmap_hold_active or self._toolmap_validating or self._serial_preview:
                return
            prompt = self._toolmap_review_prompt or self._state.get("prompt") or {}
            if prompt.get("native_state") == "blocked":
                return
            requirements = prompt.get("requirements") or []
            if not self._can_open_native_review(requirements):
                return
            review_id = prompt.get("review_id") or prompt.get("preflight_id") or (uuid.uuid4().int & 0x7fffffff) or 1
            now = time.monotonic()
            last = self._toolmap_review_last_begin
            # A QUERY can overtake normal FIFO commands. Its old completed ID
            # is not an acknowledgement of a queued BEGIN. Keep one in flight
            # until its own response/error, rather than building a backlog.
            if self._toolmap_review_begin_pending == review_id:
                return
            if last and last[0] == review_id and now - last[1] < 5:
                return
            self._toolmap_review_last_begin = (review_id, now)
            self._toolmap_review_begin_pending = review_id
            prompt["review_id"] = review_id
            prompt.setdefault("native_state", "pending")
            prompt["timer_paused"] = True
            prompt["deadline"] = None
            mapping = prompt["mapping"]
            enabled = prompt["enabled"]
        commands = ["@RME REVIEW BEGIN id=%d mapping=%s enabled=%d" %
                    (review_id, ",".join(str(mapping[i]) for i in range(int(prompt["count"]))), enabled)]
        if prompt.get("preflight_id"):
            commands[0] += " checked=1"
        # Older connectors can open review from PrintStarted before the
        # synchronous startup gate runs. Keep the same repair-before-review
        # ordering on that path too.
        if not self._preflight_gate_started:
            repairs = self._loaded_material_repair_commands()
            if repairs:
                commands = repairs + ["M865 Q"] + commands
        commands += ["@RME REVIEW TOOL id=%d logical=%d material=%s" %
                     (review_id, row["logical"], row["material"]) for row in requirements]
        commands += ["@RME REVIEW SHOW id=%d" % review_id]
        try:
            self._send_commands(commands)
        except Exception:
            with self._state_lock:
                self._toolmap_review_begin_pending = None
            raise

    def _drain_tool_review_records(self):
        """Keep wire order without doing validation on the receive thread."""
        while True:
            with self._state_lock:
                try:
                    record = self._toolmap_review_records.get_nowait()
                except queue.Empty:
                    self._toolmap_review_worker = False
                    return
            try:
                if record.get("record") in ("preflight", "preflight_error"):
                    self._handle_preflight(record)
                else:
                    self._handle_tool_review(record)
            except Exception:
                self._logger.exception("Could not process printer tool review")
                if record.get("record") in ("preflight", "preflight_error"):
                    self._fail_preflight("Could not complete printer checks", record.get("id"))

    def _handle_tool_review(self, record):
        """Validate the same mapping and fallback snapshot for LCD and web."""
        with self._state_lock:
            prompt = copy.deepcopy(self._toolmap_review_prompt or self._state.get("prompt") or {})
            if not self._toolmap_hold_active or not prompt.get("review_id") or prompt.get("failed"):
                return
            if record.get("id") != prompt["review_id"]:
                if record.get("state") in ("idle", "complete", "cancelled"):
                    self._start_native_tool_review()
                return
            review_id = prompt["review_id"]
            self._toolmap_review_begin_pending = None
            state = record.get("state")
            current = self._toolmap_review_prompt or self._state.get("prompt") or {}
            current["native_state"] = state
            if self._serial_preview and self._serial_preview.get("mapped") and state in ("submitted", "cancelled"):
                # A terminal review report also recovers a lost PREFLIGHT reply.
                self._serial_preview = None
                self._state["prompt"] = current
            if state == "complete":
                # Only acknowledge a snapshot we actually validated.
                if prompt.get("commit_revision") != record.get("revision"):
                    return
            elif state == "submitted":
                token = (review_id, record.get("revision"))
                if self._toolmap_review_processing is not None:
                    return
                self._toolmap_review_processing = token
        # Connector callbacks can synchronously run other plugins' queue hooks
        # and await metadata from our receive workers. Never hold _state_lock
        # while sending or releasing the counted job hold.
        if state == "complete":
            if not self._start_approved_serial_job():
                return
            self._release_toolmap_hold(native_complete=True)
            self._save_toolmap_defaults_later(prompt["mapping"], prompt["enabled"])
            self._logger.info("RME mapping review %s committed; startup hold released", review_id)
            return
        if state == "cancelled":
            self._printer.cancel_print()
            return
        if state != "submitted":
            self._schedule_publish()
            return
        try:
            count = int(prompt["count"])
            values = [int(value) for value in str(record["mapping"]).split(",")]
            if len(values) != count:
                raise ValueError("Incomplete printer mapping snapshot")
            used = {int(row["logical"]) for row in prompt["requirements"]}
            mapping = {i: value for i, value in enumerate(values) if value != 255 or i in used}
            if any(value < 0 or value >= count for value in mapping.values()) or len(set(mapping.values())) != len(mapping):
                raise ValueError("Assign every used logical tool before printing")
            # Native mapping deliberately leaves unused logical tools unassigned.
            # Fill host-only rows with remaining tools, not duplicate primaries.
            remaining = set(range(count)) - set(mapping.values())
            for logical in range(count):
                if logical not in mapping:
                    destination = logical if logical in remaining else min(remaining)
                    mapping[logical] = destination
                    remaining.remove(destination)
            enabled = bool(record.get("enabled"))
            self._validate_material_mapping(mapping, enabled)
            edges = {}
            if record.get("joins") != "none":
                for pair in str(record.get("joins", "")).split(","):
                    source, target = (int(value) for value in pair.split(":"))
                    if source in edges:
                        raise ValueError("Ambiguous fallback chain")
                    edges[source] = target
            selections, visited = {}, set()
            for logical in used:
                source = mapping[logical] if enabled else logical
                chain = []
                while source in edges:
                    if source in visited:
                        raise ValueError("Shared or cyclic fallback chain")
                    visited.add(source)
                    source = edges[source]
                    chain.append(source)
                selections[str(logical)] = chain
            if visited != set(edges):
                raise ValueError("Fallback chain is not attached to a used tool")
            with self._state_lock:
                loaded = copy.deepcopy(self._state.get("loaded_filaments") or [])
            fallback_commands(prompt["requirements"], loaded, mapping, enabled, selections, count)
            self._configure_validator_mapping(mapping if enabled else {})
            with self._state_lock:
                current = self._toolmap_review_prompt or self._state.get("prompt") or {}
                if current.get("review_id") != review_id or not self._toolmap_hold_active:
                    return
                current.update(mapping=mapping, enabled=enabled, commit_revision=record["revision"])
                self._state["toolmap"] = {"mapping": mapping, "enabled": enabled}
            self._send_commands(["@RME REVIEW COMMIT id=%d revision=%d" % (review_id, record["revision"])])
        except Exception as error:
            self._logger.warning("Printer mapping/fallback review rejected: %s", error)
            with self._state_lock:
                current = self._toolmap_review_prompt or self._state.get("prompt") or {}
                if current.get("review_id") == review_id:
                    current["message"] = str(error)
            self._send_commands(["@RME REVIEW REJECT id=%d" % review_id])
        finally:
            with self._state_lock:
                self._toolmap_review_processing = None
            self._persist_and_publish()

    def _configure_validator_mapping(self, mapping):
        """Give Nozzle Filament Validator the confirmed physical-tool mapping.

        The integration is optional and feature-detected. Current NFV builds
        expose ``set_tool_mapping``; older builds continue to validate without
        remap awareness and generate a clear warning in OctoPrint's log.
        """
        plugins = getattr(self._plugin_manager, "plugins", {})
        info = plugins.get("Nozzle_Filament_Validator") or plugins.get(
            "nozzle_filament_validator"
        )
        implementation = getattr(info, "implementation", None) if info else None
        setter = getattr(implementation, "set_tool_mapping", None)
        if callable(setter):
            normalized = {
                int(logical): int(physical) for logical, physical in mapping.items()
            }
            signature = tuple(sorted(normalized.items()))
            with self._validator_mapping_lock:
                if (
                    implementation is self._validator_mapping_implementation
                    and signature == self._validator_mapping_signature
                ):
                    return False
                setter(normalized)
                self._validator_mapping_implementation = implementation
                self._validator_mapping_signature = signature
            return True
        elif implementation is not None:
            self._logger.warning(
                "Nozzle Filament Validator does not expose remapped-tool validation support"
            )
        with self._validator_mapping_lock:
            self._validator_mapping_implementation = None
            self._validator_mapping_signature = None
        return False

    def _pause_toolmap_timeout(self):
        """Permanently pause this prompt's expiry after the first interaction."""
        with self._state_lock:
            prompt = self._state.get("prompt") or {}
            if prompt.get("kind") != "toolmap" or prompt.get("timer_paused") or prompt.get("spooljoin_review"):
                return
            deadline = prompt.get("deadline")
            if deadline is not None:
                prompt["remaining_seconds"] = max(0, int(deadline - time.time()))
            prompt["deadline"] = None
            prompt["timer_paused"] = True
            prompt["updated"] = int(time.time())
            self._toolmap_timer_generation += 1
        self._persist_and_publish()

    def _start_toolmap_timeout(self):
        """Cancel an untouched print safely when its configured deadline expires."""
        with self._state_lock:
            self._toolmap_timer_generation += 1
            generation = self._toolmap_timer_generation
            prompt = self._state.get("prompt") or {}
            deadline = prompt.get("deadline")
        if deadline is None:
            return

        def wait_for_deadline():
            while not self._stop.wait(0.5):
                with self._state_lock:
                    current = self._state.get("prompt") or {}
                    valid = (
                        generation == self._toolmap_timer_generation
                        and current.get("kind") == "toolmap"
                        and not current.get("timer_paused")
                    )
                    current_deadline = current.get("deadline")
                if not valid or current_deadline is None:
                    return
                if time.time() < current_deadline:
                    continue
                self._expire_toolmap_prompt()
                return

        threading.Thread(
            target=wait_for_deadline, name="rme-toolmap-timeout", daemon=True
        ).start()

    def _expire_toolmap_prompt(self):
        """Keep the firmware's current mapping and continue an untouched job."""
        with self._state_lock:
            prompt = self._state.get("prompt") or {}
            if prompt.get("kind") != "toolmap" or prompt.get("timer_paused") or prompt.get("spooljoin_review"):
                return
            current = copy.deepcopy(self._state.get("toolmap") or {})
        mapping = current.get("mapping") if current.get("enabled") else {}
        try:
            self._validate_material_mapping(mapping or {}, bool(current.get("enabled")))
        except ValueError as error:
            self._pause_toolmap_timeout()
            with self._state_lock:
                self._state["prompt"]["message"] = str(error)
            self._defer(self._persist_and_publish)
            return
        self._configure_validator_mapping(mapping or {})
        self._logger.info("Tool mapping prompt timed out; continuing with current firmware mapping")
        # Deliberately do not send TOOLMAP commands: timeout means leave the
        # printer exactly as it was, then allow NFV and the print to proceed.
        self._release_toolmap_hold()

    # -- Filament inventory synchronization -------------------------------

    @staticmethod
    def _tool_index(value):
        """Accept provider tool IDs in either integer or ``toolN`` form."""
        text = str(value)
        digits = "".join(character for character in text if character.isdigit())
        if not digits:
            raise ValueError("Filament provider did not contain a valid tool ID")
        return int(digits)

    @staticmethod
    def _public_spool_record(record):
        """Remove adapter-only fields before persisting or publishing a spool."""
        return {key: value for key, value in record.items() if not key.startswith("_")}

    def _active_spool_provider(self):
        """Resolve the current setting immediately for interactive UI actions."""
        self._spoolmanager, provider_name = self._resolve_spool_provider()
        return self._spoolmanager, provider_name

    @staticmethod
    def _gcode_text(value, maximum):
        """Return bounded text that cannot escape an M865 quoted argument."""
        return (
            str(value or "")
            .replace('"', "'")
            .replace("\r", " ")
            .replace("\n", " ")[:maximum]
        )

    @staticmethod
    def _firmware_filament_base(material):
        """Map provider material labels onto Buddy's built-in base presets."""
        normalized = "".join(
            character for character in str(material or "").upper()
            if character.isalnum()
        )
        families = (
            ("PETG", "PETG"), ("PET", "PETG"),
            ("PLA", "PLA"), ("ASA", "ASA"), ("ABS", "ABS"),
            ("HIPS", "HIPS"), ("PVB", "PVB"),
            ("POLYCARBONATE", "PC"), ("PC", "PC"),
            ("FLEX", "FLEX"), ("TPU", "FLEX"), ("TPE", "FLEX"),
            ("NYLON", "PA"), ("PA", "PA"),
            ("POLYPROPYLENE", "PP"), ("PP", "PP"),
        )
        return next(
            (base for prefix, base in families if normalized.startswith(prefix)),
            "none",
        )

    def _provider_profile_commands(self, published, provider_name):
        """Mirror external color and manufacturer profiles into firmware.

        The external provider remains authoritative. Firmware custom color and
        manufacturer slots are merely a presentation/cache layer that lets its
        local load picker show the provider's names and report them back.
        """
        if provider_name not in ("spoolmanager", "spoolman"):
            return [], {}

        commands = []
        seen_colors = set()
        color_slot = 0
        for item in published:
            color = str(item.get("color") or "#808080").lower()
            if color in seen_colors or not self._valid_color(color) or color_slot >= 8:
                continue
            seen_colors.add(color)
            name = self._gcode_text(
                item.get("color_name") or item.get("display_name") or "Color %d" % color_slot,
                15,
            )
            commands.append('M865 V%d O"%s" N"%s"' % (color_slot, color, name))
            color_slot += 1

        with self._state_lock:
            profiles = copy.deepcopy(self._state.get("manufacturers", {}).get("profiles", []))
        builtin = {
            str(item.get("name", "")).casefold()
            for item in profiles if int(item.get("builtin", 0))
        }
        custom = {
            int(item.get("slot", -1)): str(item.get("name", ""))
            for item in profiles if not int(item.get("builtin", 0))
        }
        desired_custom = []
        manufacturer_for_spool = {}
        for item in published:
            vendor = self._gcode_text(item.get("vendor"), 23)
            if not vendor:
                manufacturer_for_spool[item["database_id"]] = "none"
                continue
            if vendor.casefold() in builtin:
                manufacturer_for_spool[item["database_id"]] = vendor
                continue
            existing = next(
                (name for name in desired_custom if name.casefold() == vendor.casefold()),
                None,
            )
            if existing is None and len(desired_custom) < 8:
                desired_custom.append(vendor)
                existing = vendor
            manufacturer_for_spool[item["database_id"]] = existing or "none"

        # An empty list means the initial MANUFACTURER QUERY has not returned
        # yet. Avoid guessing that built-ins are custom; assignments to known
        # built-ins still work and the next explicit/provider sync fills custom
        # profiles after discovery.
        if profiles:
            for slot in range(8):
                wanted = desired_custom[slot] if slot < len(desired_custom) else None
                current = custom.get(slot)
                if current and (wanted is None or current.casefold() != wanted.casefold()):
                    commands.append(self._with_transaction(
                        "@RME MANUFACTURER DELETE slot=%d" % slot,
                        suppress_refresh=True,
                    ))
                if wanted and (not current or current.casefold() != wanted.casefold()):
                    commands.append(self._with_transaction(
                        "@RME MANUFACTURER CREATE slot=%d name=%s"
                        % (slot, quote(wanted, safe="-_.~")),
                        suppress_refresh=True,
                    ))
        return commands, manufacturer_for_spool

    @staticmethod
    def _provider_profile_mismatches(expected, actual):
        """Return profile slots whose committed firmware fields differ."""
        mismatches = []
        for slot, wanted in sorted(expected.items()):
            present = actual.get(slot) or {}
            if any(
                str(present.get(key, "")).casefold()
                != str(value).casefold()
                # The query does not expose visibility, so it cannot be part
                # of the persistence barrier.
                for key, value in wanted.items() if key != "visible"
            ):
                mismatches.append(slot)
        return mismatches

    def _provider_filament_set_command(self, slot, profile):
        return (
            "@RME FILAMENT SET slot=%d name=%s material=%s base=%s nozzle=%d "
            "preheat=%d bed=%d visible=%d"
            % (
                slot, profile["name"], profile["base"], profile["base"],
                profile["nozzle"], profile["preheat"],
                profile["bed"], profile["visible"],
            )
        )

    def _complete_provider_profile_sync(self):
        """Load tools only after the RME profile snapshot is authoritative."""
        with self._state_lock:
            pending = self._pending_provider_profile_sync
            if not pending or pending.get("mismatches"):
                return
            self._pending_provider_profile_sync = None
        self._send_commands(pending["assignments"])
        self._provider_firmware_signature = pending["signature"]
        with self._state_lock:
            self._state["spoolmanager"]["status"] = "synchronized"
            self._state["spoolmanager"]["error"] = None
        self._logger.info(
            "Filament provider profiles verified; queued %d tool assignments",
            len(pending["assignments"]),
        )
        self._persist_and_publish()
        with self._state_lock:
            replay = self._spool_sync_pending
            self._spool_sync_pending = None
        if replay:
            self._defer(self._sync_spoolmanager, *replay)

    def _retry_provider_profile_sync(self):
        """Retry rejected profile fields, then fail visibly instead of lying."""
        failure = None
        with self._state_lock:
            pending = self._pending_provider_profile_sync
            if not pending:
                return
            mismatches = list(pending.get("mismatches") or [])
            retries = int(pending.get("retries", 0))
            if not mismatches:
                return
            if retries >= 2:
                self._pending_provider_profile_sync = None
                failure = (
                    "Firmware did not retain provider profile fields for slots %s"
                    % ", ".join(str(slot) for slot in mismatches)
                )
                self._state["spoolmanager"]["status"] = "error"
                self._state["spoolmanager"]["error"] = failure
            else:
                pending["retries"] = retries + 1
                expected = copy.deepcopy(pending["expected"])
        if failure:
            self._logger.error(failure)
            self._persist_and_publish()
            return
        commands = [
            self._with_transaction(
                self._provider_filament_set_command(slot, expected[slot]),
                suppress_refresh=True,
            )
            for slot in mismatches
        ]
        commands.append("@RME FILAMENT QUERY")
        self._logger.warning(
            "Firmware profile verification failed for slots %s; retry %d/2",
            ",".join(str(slot) for slot in mismatches), retries + 1,
        )
        self._send_commands(commands)

    def _schedule_manufacturer_profile_sync(self):
        """Reconcile once after the firmware's manufacturer query burst."""
        if self._print_job_active():
            with self._state_lock:
                self._manufacturer_sync_pending = True
            return
        with self._manufacturer_sync_timer_lock:
            if self._manufacturer_sync_timer is not None:
                self._manufacturer_sync_timer.cancel()

            def synchronize():
                with self._manufacturer_sync_timer_lock:
                    self._manufacturer_sync_timer = None
                if self._stop.is_set():
                    return
                if self._print_job_active():
                    with self._state_lock:
                        self._manufacturer_sync_pending = True
                    return
                # Query completion is reconciliation, not a provider edit.
                # Only publish when this connection has not received the
                # current provider snapshot yet.
                self._sync_spoolmanager(False, True)

            self._manufacturer_sync_timer = threading.Timer(0.15, synchronize)
            self._manufacturer_sync_timer.daemon = True
            self._manufacturer_sync_timer.start()

    def _resume_background_queries(self):
        """Catch up deferred telemetry and provider metadata after a job."""
        if self._print_job_active():
            return
        self._refresh_stats_snapshot()
        with self._state_lock:
            synchronize_manufacturers = self._manufacturer_sync_pending
            self._manufacturer_sync_pending = False
            spool_sync = self._spool_sync_pending
            self._spool_sync_pending = None
        if synchronize_manufacturers:
            self._schedule_manufacturer_profile_sync()
        if spool_sync:
            self._defer(self._sync_spoolmanager, *spool_sync)

    def _defer_spool_sync_until_idle(self, force, push_to_firmware):
        """Coalesce provider reconciliation while a job owns serial I/O."""
        with self._state_lock:
            pending = self._spool_sync_pending or (False, False)
            self._spool_sync_pending = (
                bool(pending[0] or force),
                bool(pending[1] or push_to_firmware),
            )
            self._state["spoolmanager"]["status"] = (
                "synchronization deferred until print is idle"
            )
        self._logger.info(
            "Deferring filament-provider synchronization until print is idle"
        )

    def _refresh_spool_inventory(self):
        """Refresh UI data without waiting for firmware writes or an idle print."""
        provider, provider_name = self._active_spool_provider()
        try:
            records = provider.inventory(include_unavailable=True)
        except TypeError:
            records = provider.inventory()
        inventory = [self._public_spool_record(item) for item in records]
        selected = [dict(self._public_spool_record(item), tool=tool)
                    for tool, item in enumerate(provider.selected()) if item is not None]
        with self._state_lock:
            self._state["spoolmanager"].update(
                provider=provider_name, available=True, inventory=inventory, selected=selected,
            )
        self._persist_and_publish()

    def _sync_spoolmanager(self, force=False, push_to_firmware=True):
        """Reconcile the active inventory provider with eight firmware presets.

        The firmware limits user material names to seven characters and exposes
        eight slots. Seven slots receive stable database-ID aliases; slot seven
        is reserved for ``NEW``. Full metadata remains visible in OctoPrint.
        """
        direction = "provider-to-printer" if push_to_firmware else "read-provider"
        self._logger.info(
            "Filament synchronization requested: direction=%s force=%s",
            direction, bool(force),
        )
        with self._state_lock:
            profile_verification_active = bool(
                self._pending_provider_profile_sync
            )
            if profile_verification_active:
                pending = self._spool_sync_pending or (False, False)
                self._spool_sync_pending = (
                    bool(pending[0] or force),
                    bool(pending[1] or push_to_firmware),
                )
                self._state["spoolmanager"]["status"] = (
                    "waiting for firmware profile verification"
                )
        if profile_verification_active:
            self._logger.info(
                "Filament synchronization queued behind firmware profile verification"
            )
            return
        if self._print_job_active():
            self._defer_spool_sync_until_idle(force, push_to_firmware)
            return
        if not self._spool_sync_lock.acquire(False):
            with self._state_lock:
                pending = self._spool_sync_pending or (False, False)
                self._spool_sync_pending = (
                    bool(pending[0] or force),
                    bool(pending[1] or push_to_firmware),
                )
                self._state["spoolmanager"]["status"] = (
                    "waiting for active synchronization"
                )
            self._logger.info(
                "Filament synchronization queued behind active sync: "
                "force=%s push_to_firmware=%s",
                bool(force), bool(push_to_firmware),
            )
            return
        try:
            self._spoolmanager, provider_name = self._active_spool_provider()
            if not self._spoolmanager or not self._spoolmanager.available():
                raise SpoolManagerUnavailable("No filament inventory provider is available")

            try:
                provider_inventory = self._spoolmanager.inventory(
                    include_unavailable=True
                )
            except TypeError:
                # Preserve the original adapter contract for third-party
                # providers and test doubles which only accept no arguments.
                provider_inventory = self._spoolmanager.inventory()
            inventory = [
                self._public_spool_record(record)
                for record in provider_inventory
            ]
            selected_models = self._spoolmanager.selected()
            selected = [
                dict(self._public_spool_record(record), tool=tool)
                for tool, record in enumerate(selected_models) if record is not None
            ]
            self._logger.info(
                "Filament provider snapshot: provider=%s inventory=%d selected=%s",
                provider_name, len(inventory),
                ",".join(
                    "T%d=#%s" % (int(item["tool"]), item.get("database_id"))
                    for item in selected
                ) or "none",
            )
            records = {record["database_id"]: record for record in inventory}
            for record in selected:
                records[record["database_id"]] = {
                    key: value for key, value in record.items() if key != "tool"
                }

            with self._state_lock:
                old_published = copy.deepcopy(self._state["spoolmanager"].get("published", []))
                if self._state["spoolmanager"].get("provider") != provider_name:
                    old_published = []
                can_send = self._state["connected"] and self._state["supported"]
                machine = self._normalize_machine_topology(
                    self._state.get("machine", {})
                )
                logical_tools = int(machine.get("logical_tools", 0))
                tool_capacity = int(machine.get("tool_capacity", 0))
            if tool_capacity > 0:
                selected = [
                    item for item in selected
                    if int(item.get("tool", -1)) < tool_capacity
                ]

            selected_ids = {
                record.get("database_id") for record in selected
                if record.get("database_id") is not None
            }
            publishable_inventory = [
                record for record in inventory
                if (
                    record.get("database_id") in selected_ids
                    or (
                        record.get("is_active", True)
                        and (
                            record.get("remaining_weight") is None
                            or float(record.get("remaining_weight")) > 0
                        )
                    )
                )
            ]
            publishable_ids = {
                record.get("database_id") for record in publishable_inventory
            } | selected_ids

            # Selected spools have priority, then prior slots, then remaining
            # usable inventory. The mapping UI still receives every provider
            # profile above, including profiles also marked as templates,
            # without letting unavailable entries consume scarce firmware
            # preset slots.
            ordered_ids = []
            for record in selected + old_published + publishable_inventory:
                database_id = record.get("database_id")
                if (database_id in records
                        and database_id in publishable_ids
                        and database_id not in ordered_ids):
                    ordered_ids.append(database_id)
            ordered_ids = ordered_ids[:7]
            prior_slots = {
                item["database_id"]: item["slot"] for item in old_published
                if item.get("database_id") in ordered_ids and 0 <= int(item.get("slot", -1)) < 7
            }
            unused_slots = [slot for slot in range(7) if slot not in prior_slots.values()]
            used_aliases = set()
            published = []
            for database_id in ordered_ids:
                record = copy.deepcopy(records[database_id])
                slot = prior_slots.get(database_id)
                if slot is None:
                    slot = unused_slots.pop(0)
                alias = spool_alias(record["material"], database_id, used_aliases)
                used_aliases.add(alias)
                record.update(slot=slot, alias=alias)
                published.append(record)
            published.sort(key=lambda item: item["slot"])
            # Seven menu presets plus NEW cannot represent eight distinct
            # loaded spools. Extra selections use Buddy's per-tool ad-hoc
            # storage instead of silently dropping the eighth assignment.
            assigned_profiles = list(published)
            for database_id in sorted(selected_ids - set(ordered_ids)):
                record = copy.deepcopy(records[database_id])
                alias = spool_alias(record["material"], database_id, used_aliases)
                used_aliases.add(alias)
                record.update(slot=None, alias=alias)
                assigned_profiles.append(record)

            firmware_signature = (
                tuple(
                    (
                        item.get("slot"), item.get("alias"), item.get("database_id"),
                        item.get("material"), item.get("vendor"), item.get("color"),
                        item.get("color_name"), item.get("display_name"),
                        int(item.get("nozzle_temperature", 0)),
                        int(item.get("bed_temperature", 0)),
                    )
                    for item in assigned_profiles
                ),
                tuple(
                    (int(item.get("tool", 0)), item.get("database_id"))
                    for item in selected
                ),
            )
            # Publish the alias map before queueing M865 Q. OctoPrint's serial
            # worker may return the loadout while this reconciliation thread is
            # still running, and the receive side must recognize every alias.
            with self._state_lock:
                pending = self._state["spoolmanager"].get("pending_new")
                pending_queue = copy.deepcopy(
                    self._state["spoolmanager"].get("pending_new_queue", [])
                )
                pending_provider_sync = self._state["spoolmanager"].get(
                    "pending_provider_sync"
                )
                self._state["spoolmanager"] = {
                    "available": True,
                    "provider": provider_name,
                    "status": "synchronizing" if can_send else "ready; printer disconnected",
                    "inventory": inventory,
                    "published": published,
                    "assigned_profiles": assigned_profiles,
                    "selected": selected,
                    "pending_new": pending,
                    "pending_new_queue": pending_queue,
                    "pending_provider_sync": pending_provider_sync,
                    "last_sync": int(time.time()),
                    "error": None,
                }
                self._refresh_active_tool_locked()
            should_push = can_send and push_to_firmware and not pending_provider_sync
            if should_push and self._print_job_active():
                self._defer_spool_sync_until_idle(force, push_to_firmware)
                should_push = False
            profile_commands, manufacturer_by_spool = self._provider_profile_commands(
                assigned_profiles, provider_name
            )
            metadata_changed = (
                force or self._provider_firmware_signature != firmware_signature
            )
            self._logger.info(
                "Filament sync decision: provider=%s connected=%s supported=%s "
                "pending_confirmation=%s push_requested=%s should_push=%s "
                "metadata_changed=%s",
                provider_name, bool(can_send), bool(self._state.get("supported")),
                bool(pending_provider_sync), bool(push_to_firmware),
                bool(should_push), bool(metadata_changed),
            )
            if should_push and metadata_changed and profile_commands:
                self._send_commands(profile_commands)
            if should_push and metadata_changed:
                by_slot = {item["slot"]: item for item in published}
                commands = []
                expected_profiles = {}
                for slot in range(7):
                    item = by_slot.get(slot)
                    if item:
                        nozzle = max(0, min(500, int(item["nozzle_temperature"])))
                        bed = max(0, min(500, int(item["bed_temperature"])))
                        base = self._firmware_filament_base(item.get("material"))
                        profile = {
                            "name": item["alias"], "base": base,
                            "nozzle": nozzle, "preheat": max(0, nozzle - 40),
                            "bed": bed, "visible": 1,
                        }
                    else:
                        profile = {
                            "name": "EMPTY", "base": "none", "nozzle": 215,
                            "preheat": 170, "bed": 60, "visible": 0,
                        }
                    expected_profiles[slot] = profile
                    commands.append(self._provider_filament_set_command(slot, profile))
                expected_profiles[7] = {
                    "name": "NEW", "base": "PLA", "nozzle": 215,
                    "preheat": 170, "bed": 60, "visible": 1,
                }
                commands.append(self._provider_filament_set_command(
                    7, expected_profiles[7]
                ))
                commands = [
                    self._with_transaction(command, suppress_refresh=True)
                    for command in commands
                ]
            if should_push and metadata_changed:
                # Reassert selected tool assignments after reconnects and after
                # inventory edits; publishing a preset alone does not mark it as
                # physically loaded in Buddy's M865 metadata.
                slot_by_id = {item["database_id"]: item for item in assigned_profiles}
                assignments = []
                selected_tools = {int(item["tool"]) for item in selected}
                tool_count = max(logical_tools, max(selected_tools, default=-1) + 1)
                for tool in range(tool_count):
                    if tool not in selected_tools:
                        # M865 intentionally rejects the display-only "---"
                        # name, and neither maintained 6.6.3 nor 6.8.1 exposes
                        # a metadata-only unloaded-material command. Preserve
                        # the firmware assignment instead of fabricating a
                        # physical unload; manufacturer has an explicit clear.
                        assignments.append(self._with_transaction(
                            "@RME MANUFACTURER ASSIGN tool=%d name=none" % tool,
                            suppress_refresh=True,
                        ))
                for selected_item in selected:
                    item = slot_by_id.get(selected_item["database_id"])
                    if item:
                        # New firmware owns profile and material as independent
                        # loaded fields. Assign both explicitly before the
                        # legacy M865 color operation. M865 deliberately omits
                        # J, so it cannot collapse S/material back into the
                        # seven-character P/profile alias. Keeping the matching
                        # M865 load makes this batch usable on older 6.5.7,
                        # 6.6.3, and early 6.8.1 RME builds as well.
                        base = self._firmware_filament_base(item.get("material"))
                        if item["slot"] is None:
                            nozzle = max(0, min(500, int(item["nozzle_temperature"])))
                            bed = max(0, min(500, int(item["bed_temperature"])))
                            assignments.append(
                                'M865 X R N"%s" J"%s" T%d P%d B%d G%d L%d O"%s"'
                                % (item["alias"], base, nozzle, max(0, nozzle - 40), bed,
                                   int(base == "FLEX"), selected_item["tool"], item["color"])
                            )
                        else:
                            assignments.append(self._with_transaction(
                                "@RME FILAMENT ASSIGN tool=%d profile=%s material=%s"
                                % (selected_item["tool"], item["alias"], base),
                                suppress_refresh=True,
                            ))
                            assignments.append(
                                'M865 U%d L%d O"%s"'
                                % (item["slot"], selected_item["tool"], item["color"])
                            )
                        manufacturer = manufacturer_by_spool.get(
                            item["database_id"], "none"
                        )
                        assignments.append(self._with_transaction(
                            "@RME MANUFACTURER ASSIGN tool=%d name=%s"
                            % (selected_item["tool"], quote(manufacturer, safe="-_.~")),
                            suppress_refresh=True,
                        ))
                assignments.append("M865 Q")
                with self._state_lock:
                    self._pending_provider_profile_sync = {
                        "expected": expected_profiles,
                        "assignments": assignments,
                        "signature": firmware_signature,
                        "retries": 0,
                        "mismatches": [],
                    }
                    self._state["spoolmanager"]["status"] = "verifying firmware profiles"
                commands.append("@RME FILAMENT QUERY")
                self._send_commands(commands)
                self._logger.info(
                    "Filament provider-to-printer profiles queued for verification: "
                    "profiles=%d assignments=%d selected_tools=%s",
                    len(commands), len(assignments),
                    ",".join("T%d" % tool for tool in sorted(selected_tools))
                    or "none",
                )

            with self._state_lock:
                if should_push and not metadata_changed:
                    self._state["spoolmanager"]["status"] = "synchronized"
                elif can_send and pending_provider_sync:
                    self._state["spoolmanager"]["status"] = "provider change awaiting confirmation"
            self._persist_and_publish()
        except SpoolManagerUnavailable as exc:
            with self._state_lock:
                self._state["spoolmanager"].update(
                    available=False, status="unavailable", error=str(exc)
                )
            self._persist_and_publish()
        except Exception as exc:
            self._logger.exception("SpoolManager synchronization failed")
            with self._state_lock:
                self._state["spoolmanager"].update(status="error", error=str(exc))
            self._persist_and_publish()
        finally:
            self._spool_sync_lock.release()
            # Requests arriving while this synchronization owned the lock are
            # coalesced rather than discarded.  Replay them immediately when
            # idle; print-deferred requests remain for the print lifecycle to
            # resume safely.
            replay = None
            if not self._print_job_active():
                with self._state_lock:
                    replay = self._spool_sync_pending
                    self._spool_sync_pending = None
            if replay:
                self._logger.info(
                    "Replaying queued filament synchronization: force=%s "
                    "push_to_firmware=%s",
                    bool(replay[0]), bool(replay[1]),
                )
                self._defer(self._sync_spoolmanager, *replay)

    def _resolve_spool_provider(self):
        """Choose exactly one inventory backend.

        An explicitly selected external provider never falls back silently to
        the built-in database. In Automatic mode the built-in backend is used
        only when neither external plugin is available.
        """
        preference = str(self._settings.get(["spool_provider"], merged=True) or "auto").lower()
        providers = {
            "spoolmanager": getattr(self, "_spoolmanager_bridge", None),
            "spoolman": getattr(self, "_spoolman_bridge", None),
            "internal": getattr(self, "_internal_spool_bridge", None),
        }
        if preference in ("spoolmanager", "spoolman"):
            return providers[preference], preference
        # Older settings may still contain ``internal``. Once an external
        # provider is installed it owns the inventory unconditionally; the
        # local backend is only a no-provider fallback.
        if preference == "internal":
            for name in ("spoolmanager", "spoolman"):
                candidate = providers[name]
                if candidate is not None and candidate.available():
                    return candidate, name
            return providers["internal"], "internal"
        for name in ("spoolmanager", "spoolman"):
            candidate = providers[name]
            if candidate is not None and candidate.available():
                return candidate, name
        return providers["internal"], "internal"

    def _handle_spoolmanager_event(self, event, payload):
        """Prompt before applying external SpoolManager selection changes."""
        _, provider_name = self._active_spool_provider()
        if provider_name != "spoolmanager":
            return
        if event.endswith("_spool_selected"):
            tool = self._tool_index(payload.get("toolId", payload.get("tool", 0)))
            database_id = int(payload.get("databaseId", payload.get("database_id")))
            with self._state_lock:
                previous = next((
                    item for item in self._state["spoolmanager"].get("selected", [])
                    if int(item.get("tool", -1)) == tool
                ), None)
            # SpoolManager emits spool_selected while merely reading its saved
            # selections. An identical event is not a user configuration edit.
            if previous and int(previous.get("database_id", -1)) == database_id:
                return
            if self._consume_expected_provider_event(tool, database_id):
                self._sync_spoolmanager(True, False)
                return
            self._sync_spoolmanager(True, False)
            self._queue_provider_sync_prompt(tool, database_id)
        elif event.endswith("_spool_deselected"):
            tool = self._tool_index(payload.get("toolId", payload.get("tool", 0)))
            with self._state_lock:
                previously_selected = any(
                    int(item.get("tool", -1)) == tool
                    for item in self._state["spoolmanager"].get("selected", [])
                )
            if not previously_selected:
                return
            if self._consume_expected_provider_event(tool, None):
                self._sync_spoolmanager(True, False)
                return
            self._sync_spoolmanager(True, False)
            self._queue_provider_sync_prompt(tool, None)
        else:
            self._sync_spoolmanager(True)

    def _handle_spoolman_event(self):
        """Prompt for Spoolman selection/configuration changes when active."""
        _, provider_name = self._active_spool_provider()
        if provider_name == "spoolman":
            self._sync_spoolmanager(True, False)
            with self._state_lock:
                expected = self._expected_spoolman_event_until > time.monotonic()
                self._expected_spoolman_event_until = 0
            if expected:
                return
            self._queue_provider_sync_prompt(None, None)

    def _mark_expected_provider_event(self, tool, database_id):
        """Suppress the echo of a provider event initiated from firmware/UI."""
        with self._state_lock:
            now = time.monotonic()
            self._expected_provider_events = {
                key: expiry for key, expiry in self._expected_provider_events.items()
                if expiry > now
            }
            self._expected_provider_events[(int(tool), database_id)] = now + 5
            self._expected_spoolman_event_until = now + 5

    def _consume_expected_provider_event(self, tool, database_id):
        with self._state_lock:
            key = (int(tool), database_id)
            expiry = self._expected_provider_events.pop(key, 0)
        return expiry > time.monotonic()

    def _queue_provider_sync_prompt(self, tool, database_id):
        """Persist a provider-to-printer confirmation across browser refreshes."""
        with self._state_lock:
            selected = copy.deepcopy(self._state["spoolmanager"].get("selected", []))
            item = next(
                (entry for entry in selected if tool is not None and int(entry.get("tool", -1)) == int(tool)),
                None,
            )
            if tool is None:
                change_message = "filament provider configuration"
            elif database_id is None:
                change_message = "T%d cleared" % int(tool)
            else:
                name = (item or {}).get("display_name", "spool %s" % database_id)
                change_message = "T%d to %s" % (int(tool), name)
            pending = self._state["spoolmanager"].get("pending_provider_sync") or {}
            changes = list(pending.get("changes") or [])
            # Upgrade an older persisted single-change prompt without losing it.
            if not changes and pending and "tool" in pending:
                changes.append({
                    "tool": pending.get("tool"),
                    "database_id": pending.get("database_id"),
                    "message": pending.get("change_message") or pending.get(
                        "message", "Filament selection changed"
                    ),
                })
            change = {
                "tool": tool, "database_id": database_id,
                "message": change_message,
            }
            change_key = "all" if tool is None else int(tool)
            changes = [
                entry for entry in changes
                if (
                    "all" if entry.get("tool") is None
                    else int(entry.get("tool"))
                ) != change_key
            ]
            changes.append(change)
            changes.sort(
                key=lambda entry: (
                    -1 if entry.get("tool") is None else int(entry.get("tool"))
                )
            )
            # Provider inventory refreshes can repeat every tool selection.
            # Do not rewrite timestamps, persist, or broadcast an unchanged set.
            if changes == pending.get("changes"):
                return
            if len(changes) == 1:
                if tool is None:
                    message = "The filament provider configuration changed. Apply it to the printer?"
                elif database_id is None:
                    message = "SpoolManager cleared tool T%d. Clear it on the printer?" % int(tool)
                else:
                    message = "SpoolManager selected %s for T%d. Apply it to the printer?" % (
                        name, int(tool)
                    )
            else:
                summary = "; ".join(entry["message"] for entry in changes)
                message = "SpoolManager changed %s. Apply all %d changes to the printer?" % (
                    summary, len(changes)
                )
            self._state["spoolmanager"]["pending_provider_sync"] = {
                "tool": tool,
                "database_id": database_id,
                "changes": changes,
                "message": message,
                "updated": int(time.time()),
            }
            self._state["spoolmanager"]["status"] = "provider change awaiting confirmation"
        self._persist_and_publish()

    def _sync_filaments_from_printer(self):
        """Make firmware M865 assignments authoritative for one reconciliation."""
        with self._state_lock:
            can_send = self._state["connected"] and self._state["supported"]
            if not can_send:
                raise RuntimeError("RME printer is not connected")
            self._state["spoolmanager"]["pending_provider_sync"] = None
            machine = self._state.get("machine", {})
            count = int(machine.get("logical_tools") or machine.get("hotends") or 1)
            self._printer_selection_read = set(range(count))
            self._state["spoolmanager"]["status"] = "reading selections from printer"
        self._logger.info(
            "Machine-to-provider filament synchronization requested; querying M865 loadout"
        )
        self._send_command("M865 Q")
        self._persist_and_publish()

    def _initialize_spool_sync(self):
        """Load aliases first, then import printer assignments on connection."""
        self._sync_spoolmanager(True, False)
        with self._state_lock:
            can_send = self._state["connected"] and self._state["supported"]
        if can_send:
            self._send_command("M865 Q")

    def _sync_filaments_to_printer(self):
        """Publish provider presets and assignments after explicit acceptance."""
        with self._state_lock:
            self._state["spoolmanager"]["pending_provider_sync"] = None
            self._state["spoolmanager"]["status"] = "applying provider selections"
            # Applying is an explicit repair request too.  Do not let an old
            # content signature suppress republishing profiles that predate
            # Buddy's persistent base-material association.
            self._provider_firmware_signature = None
        # Make acceptance durable before synchronization.  A print can defer
        # the serial batch and another sync can briefly own its lock; neither
        # condition should resurrect a prompt the user already accepted.
        self._persist_and_publish()
        self._sync_spoolmanager(True, True)

    def _select_spool_from_octoprint(self, tool, database_id):
        """Select from the RME tab and update both provider and firmware."""
        tool = self._tool_index(tool)
        database_id = int(database_id)
        provider, _ = self._active_spool_provider()
        self._mark_expected_provider_event(tool, database_id)
        provider.select(tool, database_id)
        self._refresh_provider_clients(provider)
        with self._state_lock:
            queue = self._pending_spool_queue_locked()
            if any(int(item["tool"]) == tool for item in queue):
                self._remove_pending_spool_locked(tool)
        self._sync_spoolmanager(True)

    def _deselect_spool_from_octoprint(self, tool):
        """Clear one tool in the active provider and on the printer."""
        tool = self._tool_index(tool)
        provider, _ = self._active_spool_provider()
        self._mark_expected_provider_event(tool, None)
        provider.deselect(tool)
        self._refresh_provider_clients(provider)
        self._sync_spoolmanager(True)

    @staticmethod
    def _refresh_provider_clients(provider):
        """Ask an external provider to invalidate any open frontend caches."""
        refresh = getattr(provider, "refresh_clients", None)
        if callable(refresh):
            refresh()

    def _apply_spool_selections(self, selections):
        """Apply several tool assignments, then publish one coherent batch.

        The SpoolManager page lets an operator stage every tool before saving.
        Validate the complete request before mutating SpoolManager so an invalid
        row cannot leave a half-applied mapping, and synchronize Buddy only once
        after all provider selections have changed.
        """
        if not isinstance(selections, list) or not selections:
            raise ValueError("At least one spool selection is required")
        provider, _ = self._active_spool_provider()
        normalized = []
        seen_tools = set()
        for selection in selections:
            if not isinstance(selection, dict) or "tool" not in selection:
                raise ValueError("Each spool selection requires a tool")
            tool = self._tool_index(selection["tool"])
            if tool in seen_tools:
                raise ValueError("Tool %d was included more than once" % tool)
            seen_tools.add(tool)
            database_id = selection.get("database_id")
            if database_id in (None, ""):
                database_id = None
            else:
                database_id = int(database_id)
                spool = provider.get(database_id)
                if spool is None:
                    raise ValueError("Spool %d does not exist" % database_id)
                with self._state_lock:
                    loaded = next((row for row in self._state.get("loaded_filaments", [])
                                   if int(row.get("tool", -1)) == tool), {})
                if not compatible(loaded_material(loaded), spool.get("material")):
                    raise ValueError("Spool material must match the known loaded material for T%d" % tool)
            normalized.append((tool, database_id))

        for tool, database_id in sorted(normalized):
            self._mark_expected_provider_event(tool, database_id)
            if database_id is None:
                provider.deselect(tool)
            else:
                provider.select(tool, database_id)
                with self._state_lock:
                    queue = self._pending_spool_queue_locked()
                    if any(int(item["tool"]) == tool for item in queue):
                        self._remove_pending_spool_locked(tool)
        self._refresh_provider_clients(provider)
        with self._state_lock:
            # Saving the complete integration page is itself explicit consent
            # to reconcile the provider with the printer. Do not leave an old
            # one-tool confirmation blocking the coherent publish below.
            self._state["spoolmanager"]["pending_provider_sync"] = None
            self._provider_firmware_signature = None
        self._logger.info(
            "Applied staged filament-provider mapping: %s",
            ", ".join(
                "T%d=%s" % (tool, "none" if database_id is None else "#%d" % database_id)
                for tool, database_id in sorted(normalized)
            ),
        )
        self._sync_spoolmanager(True)

    def _begin_new_spool(self, tool):
        """Open the persistent creation form without requiring an LCD request."""
        tool = self._tool_index(tool)
        defaults = self.get_settings_defaults()
        self._enqueue_pending_spool({
            "tool": tool,
            "display_name": "New spool on tool %d" % tool,
            "vendor": "",
            "material": "PLA",
            "profile": "",
            "color": "#808080",
            "color_name": "",
            "total_weight": self._settings.get_int(["spoolmanager_default_weight"])
            or defaults["spoolmanager_default_weight"],
            "nozzle_temperature": 215,
            "bed_temperature": 60,
        }, activate=True)
        self._persist_and_publish()

    def _pending_spool_queue_locked(self):
        """Normalize legacy single-draft state into a per-tool durable queue."""
        spool_state = self._state["spoolmanager"]
        active = spool_state.get("pending_new")
        queue = copy.deepcopy(spool_state.get("pending_new_queue") or [])
        if active:
            active_tool = int(active["tool"])
            if not any(int(item.get("tool", -1)) == active_tool for item in queue):
                queue.insert(0, copy.deepcopy(active))
        normalized = []
        positions = {}
        for item in queue:
            tool = int(item["tool"])
            item = copy.deepcopy(item)
            item["tool"] = tool
            if tool in positions:
                normalized[positions[tool]] = item
            else:
                positions[tool] = len(normalized)
                normalized.append(item)
        normalized.sort(key=lambda item: int(item["tool"]))
        spool_state["pending_new_queue"] = normalized
        if active:
            active_tool = int(active["tool"])
            spool_state["pending_new"] = next(
                (copy.deepcopy(item) for item in normalized
                 if int(item["tool"]) == active_tool),
                copy.deepcopy(normalized[0]) if normalized else None,
            )
        elif normalized:
            spool_state["pending_new"] = copy.deepcopy(normalized[0])
        return normalized

    def _enqueue_pending_spool(self, record, activate=False):
        """Add or replace one tool's draft without discarding other tools."""
        record = copy.deepcopy(record)
        record["tool"] = self._tool_index(record["tool"])
        with self._state_lock:
            queue = self._pending_spool_queue_locked()
            queue = [
                item for item in queue if int(item["tool"]) != record["tool"]
            ]
            queue.append(record)
            queue.sort(key=lambda item: int(item["tool"]))
            self._state["spoolmanager"]["pending_new_queue"] = queue
            active = self._state["spoolmanager"].get("pending_new")
            if (
                activate or not active
                or int(active.get("tool", -1)) == record["tool"]
            ):
                self._state["spoolmanager"]["pending_new"] = copy.deepcopy(record)

    def _activate_pending_spool(self, tool):
        """Choose which queued tool draft the shared editor displays."""
        tool = self._tool_index(tool)
        with self._state_lock:
            queue = self._pending_spool_queue_locked()
            record = next(
                (item for item in queue if int(item["tool"]) == tool), None
            )
            if record is None:
                raise ValueError("There is no pending spool for tool %d" % tool)
            self._state["spoolmanager"]["pending_new"] = copy.deepcopy(record)
        self._persist_and_publish()

    def _remove_pending_spool_locked(self, tool):
        queue = self._pending_spool_queue_locked()
        active = self._state["spoolmanager"].get("pending_new")
        active_tool = None if not active else int(active["tool"])
        queue = [item for item in queue if int(item["tool"]) != int(tool)]
        self._state["spoolmanager"]["pending_new_queue"] = queue
        next_active = None
        if active_tool is not None and active_tool != int(tool):
            next_active = next(
                (item for item in queue if int(item["tool"]) == active_tool),
                None,
            )
        self._state["spoolmanager"]["pending_new"] = copy.deepcopy(
            next_active or (queue[0] if queue else None)
        )

    def _cancel_pending_spool(self):
        """Dismiss only the active tool draft and advance to the next one."""
        with self._state_lock:
            pending = self._state["spoolmanager"].get("pending_new")
            if pending:
                self._remove_pending_spool_locked(int(pending["tool"]))
        self._persist_and_publish()

    def _accept_firmware_spool(self, record):
        with self._state_lock:
            pending = self._printer_selection_read
        try:
            self._apply_firmware_spool(record)
        except Exception:
            with self._state_lock:
                if pending is not None and self._printer_selection_read is pending:
                    self._printer_selection_read = None
                    self._state["spoolmanager"]["status"] = "printer selection sync failed"
            self._persist_and_publish()
            raise
        with self._state_lock:
            if pending is None or self._printer_selection_read is not pending:
                return
            pending.discard(int(record["tool"]))
            if pending:
                return
            self._printer_selection_read = None
            spool_state = self._state["spoolmanager"]
            if spool_state.get("status") in ("reading selections from printer", "synchronizing"):
                spool_state["status"] = (
                    "spool details required" if spool_state.get("pending_new")
                    else "synchronized"
                )
        self._persist_and_publish()

    def _apply_firmware_spool(self, record):
        """Apply an LCD-side material choice to the active provider.

        A known short alias selects an existing spool. ``NEW`` or a normal
        firmware material opens a persistent creation form in OctoPrint using
        the material and color that the operator chose locally.
        """
        material = record.get("material", "")
        profile = record.get("profile") or material
        tool = int(record["tool"])
        provider, provider_name = self._active_spool_provider()
        with self._state_lock:
            published = copy.deepcopy(self._state["spoolmanager"].get("assigned_profiles", [])
                                      + self._state["spoolmanager"].get("published", []))
            selected = copy.deepcopy(self._state["spoolmanager"].get("selected", []))
        match = next((item for item in published if item["alias"] == profile), None)
        # The printer retains aliases even when their spools are no longer in
        # the seven currently published preset slots. Resolve only an exact,
        # unambiguous identity from the full provider inventory; never guess
        # from material/color, which multiple physical spools can share.
        if match is None and re.fullmatch(r"(?:[A-Z0-9]{1,3}-[0-9A-Z]{3}|S[0-9A-Z]{6})", profile):
            inventory_method = getattr(provider, "inventory", None)
            if callable(inventory_method):
                try:
                    inventory = inventory_method(include_unavailable=True)
                except TypeError:
                    inventory = inventory_method()
                candidates = []
                for item in inventory:
                    alias = spool_alias(item["material"], item["database_id"])
                    collision_alias = spool_alias(item["material"], item["database_id"], {alias})
                    if profile in (alias, collision_alias):
                        candidates.append(item)
                if len(candidates) == 1:
                    match = candidates[0]
        current = next((item for item in selected if int(item.get("tool", -1)) == tool), None)
        self._logger.info(
            "Firmware filament report: tool=T%d material=%s profile=%s "
            "provider=%s alias_match=%s current_spool=%s",
            tool, material or "none", profile or "none", provider_name,
            None if match is None else match.get("database_id"),
            None if current is None else current.get("database_id"),
        )
        if match:
            if not current or current["database_id"] != match["database_id"]:
                self._logger.info(
                    "Applying firmware filament selection to provider: "
                    "tool=T%d profile=%s spool=#%s",
                    tool, profile, match["database_id"],
                )
                self._mark_expected_provider_event(tool, match["database_id"])
                provider.select(tool, match["database_id"])
                self._refresh_provider_clients(provider)
                # Import only. Rewriting all printer assignments here races
                # the remaining records in this same firmware snapshot.
                self._sync_spoolmanager(True, False)
            else:
                expected_vendor = self._gcode_text(match.get("vendor"), 23)
                # Loaded colors are RGB only. Firmware derives their labels
                # from a shared palette (built-ins win over custom names).
                # A per-spool label/display name cannot round-trip here, and
                # treating it as identity causes M865 Q -> full sync loops.
                mismatch = (
                    str(record.get("color", "")).lower()
                    != str(match.get("color", "")).lower()
                    or (
                        record.get("vendor") not in (None, "", "None")
                        and str(record.get("vendor", "")).casefold()
                        != expected_vendor.casefold()
                    )
                )
                if mismatch:
                    # External metadata owns the slot. A front-panel edit to a
                    # linked alias is corrected back to the provider's color
                    # and manufacturer rather than forking a local RME record.
                    self._sync_spoolmanager(True, True)
                else:
                    self._logger.info(
                        "Firmware filament selection already matches provider: "
                        "tool=T%d profile=%s spool=#%s",
                        tool, profile, match["database_id"],
                    )
            return
        if material == "---":
            if current:
                self._logger.info(
                    "Clearing provider filament selection from firmware report: tool=T%d",
                    tool,
                )
                self._mark_expected_provider_event(tool, None)
                provider.deselect(tool)
                self._refresh_provider_clients(provider)
                self._sync_spoolmanager(False, False)
            return

        # This state is intentionally persisted independently of firmware
        # dialogs, so a refresh cannot lose partially entered spool details.
        defaults = self.get_settings_defaults()
        self._logger.warning(
            "Firmware filament profile has no published provider alias: "
            "tool=T%d material=%s profile=%s; opening new-spool workflow",
            tool, material or "none", profile or "none",
        )
        self._enqueue_pending_spool({
            "tool": tool,
            "display_name": "New spool on tool %d" % tool,
            "vendor": "" if str(record.get("vendor", "")).lower() == "none" else record.get("vendor", ""),
            "material": "PLA" if material == "NEW" else material,
            "profile": profile,
            "color": record.get("color") if self._valid_color(record.get("color")) else "#808080",
            "color_name": record.get("color_name") if record.get("color_name") != "None" else "",
            "total_weight": self._settings.get_int(["spoolmanager_default_weight"]) or defaults["spoolmanager_default_weight"],
            "nozzle_temperature": 215,
            "bed_temperature": 60,
        })
        if current:
            self._mark_expected_provider_event(tool, None)
            provider.deselect(tool)
            self._refresh_provider_clients(provider)
        self._persist_and_publish()

    def _create_spool(self, data):
        """Validate the remote form, create/select the spool, then assign Buddy."""
        with self._state_lock:
            pending = copy.deepcopy(self._state["spoolmanager"].get("pending_new") or {})
        if not pending:
            raise ValueError("There is no pending printer-side spool selection")
        values = dict(pending)
        values.update(data)
        if not str(values.get("display_name", "")).strip() or not str(values.get("material", "")).strip():
            raise ValueError("Spool name and material are required")
        weight = float(values["total_weight"])
        if weight <= 0:
            raise ValueError("Spool weight must be greater than zero")
        values.update(
            total_weight=weight,
            diameter=self._settings.get_float(["spoolmanager_default_diameter"]) or 1.75,
            density=self._settings.get_float(["spoolmanager_default_density"]) or 1.24,
            nozzle_temperature=int(values.get("nozzle_temperature", 215)),
            bed_temperature=int(values.get("bed_temperature", 60)),
        )
        provider, _ = self._active_spool_provider()
        created = provider.create(values)
        provider.select(int(pending["tool"]), created["database_id"])
        self._refresh_provider_clients(provider)
        with self._state_lock:
            self._remove_pending_spool_locked(int(pending["tool"]))
        self._sync_spoolmanager(True)

    # -- Machine profile ----------------------------------------------------

    def _apply_machine_profile(self):
        with self._state_lock:
            machine = self._normalize_machine_topology(
                copy.deepcopy(self._state.get("machine", {}))
            )
        required = (
            "x_min", "x_max", "y_min", "y_max", "z_min", "z_max",
            "feed_x", "feed_y", "feed_z", "logical_tools", "single_nozzle",
        )
        if not all(key in machine for key in required):
            raise RuntimeError("Machine discovery has not completed")
        manager = self._printer_profile_manager
        profile = copy.deepcopy(manager.get_current_or_default())
        if int(machine.get("tool_capacity", 0)) == 8 and int(machine.get("hotends", 0)) in (1, 8):
            # INDX's passive slots do not remove the bed/chamber controls.
            # OctoPrint rejects its chamber API unless this capability is set.
            profile["heatedBed"] = True
            profile["heatedChamber"] = True
        profile["volume"].update(
            width=float(machine["x_max"]) - float(machine["x_min"]),
            depth=float(machine["y_max"]) - float(machine["y_min"]),
            height=float(machine["z_max"]) - float(machine["z_min"]),
            formFactor="rectangular",
            origin="lowerleft",
            custom_box={
                "x_min": float(machine["x_min"]), "x_max": float(machine["x_max"]),
                "y_min": float(machine["y_min"]), "y_max": float(machine["y_max"]),
                "z_min": float(machine["z_min"]), "z_max": float(machine["z_max"]),
            },
        )
        count = int(machine["logical_tools"])
        profile["extruder"].update(
            count=count,
            sharedNozzle=bool(int(machine["single_nozzle"])),
            offsets=[(0, 0)] * count,
        )
        for axis in ("x", "y", "z"):
            profile["axes"][axis]["speed"] = float(machine["feed_" + axis]) * 60.0
        manager.save(profile, allow_overwrite=True)
        self._logger.info("Updated OctoPrint printer profile from RME machine discovery")

    # -- RME USB storage ---------------------------------------------------

    @staticmethod
    def _public_manifest(
        manifest, status=None, error=None, recovery_active=False
    ):
        """Return provenance and recovery state without exposing a Pi path."""
        if not manifest:
            return None
        value = {
            key: manifest.get(key) for key in (
                "remote_path", "source_name", "size", "sha256", "transport",
                "kind", "offset", "resumed", "created",
            )
        }
        value["status"] = status or manifest.get("status") or "interrupted"
        value["error"] = error
        # Status is durable provenance, not proof that a process-local worker
        # still exists. The browser must never disable recovery controls from
        # a stale queued/transferring value after a reload or failed worker.
        value["recovery_active"] = bool(recovery_active)
        value["source_available"] = bool(
            manifest.get("source_path") and os.path.isfile(manifest["source_path"])
        )
        return value

    def _stage_transfer_source(self, local_path):
        """Retain upload bytes across OctoPrint and printer reconnects."""
        source_name = secure_filename(os.path.basename(str(local_path))) or "upload.bin"
        destination = os.path.join(
            self._transfer_directory, uuid.uuid4().hex + "--" + source_name
        )
        shutil.copyfile(local_path, destination)
        with open(destination, "rb") as retained:
            os.fsync(retained.fileno())
        return destination, source_name

    def _write_file_with_manifest(
        self, local_path, remote_path, kind="file", resume_manifest=None, **kwargs
    ):
        """Write through FILE while durably preserving current-firmware provenance."""
        # Lightweight unit/plugin harnesses may exercise transfer routing
        # without running OctoPrint's startup lifecycle.
        if self._manifest_store is None:
            return self._file_service.write_file(local_path, remote_path, **kwargs)
        manifest = dict(resume_manifest or {})
        created_source = False
        if resume_manifest:
            source_path = manifest.get("source_path")
            if not source_path or not os.path.isfile(source_path):
                raise FileServiceError(
                    "The saved source file is unavailable; discard the printer partial"
                )
        else:
            if self._manifest_store.get():
                raise FileServiceError(
                    "An interrupted printer upload must be resumed or discarded first"
                )
            source_path, source_name = self._stage_transfer_source(local_path)
            created_source = True
            manifest = {
                "version": 1,
                "source_path": source_path,
                "source_name": source_name,
                "remote_path": str(remote_path).replace("\\", "/").lstrip("/"),
                "kind": str(kind),
                "created": int(time.time()),
                "offset": 0,
            }

        def update_manifest(transport, size, digest):
            if resume_manifest and (
                int(manifest.get("size", -1)) != int(size)
                or str(manifest.get("sha256", "")).lower() != str(digest).lower()
            ):
                raise FileServiceError(
                    "The retained source no longer matches the interrupted upload"
                )
            manifest.update(
                transport=transport, size=int(size), sha256=str(digest).lower(),
                status="transferring",
            )
            self._manifest_store.save(manifest)
            with self._state_lock:
                self._state["storage"]["partial"] = self._public_manifest(
                    manifest, status="transferring", recovery_active=True
                )
            self._persist_and_publish()

        def complete_manifest():
            self._manifest_store.clear()
            with self._state_lock:
                self._state["storage"]["partial"] = None
            try:
                os.unlink(source_path)
            except FileNotFoundError:
                pass
            self._persist_and_publish()

        try:
            return self._file_service.write_file(
                source_path, remote_path,
                manifest_update=update_manifest,
                manifest_complete=complete_manifest,
                **kwargs
            )
        except Exception as exc:
            saved = self._manifest_store.get()
            if not saved and created_source:
                try:
                    os.unlink(source_path)
                except FileNotFoundError:
                    pass
            elif saved:
                with self._state_lock:
                    self._state["storage"]["partial"] = self._public_manifest(
                        saved, status="interrupted", error=str(exc)
                    )
                self._persist_and_publish()
            if getattr(
                self._file_service, "transport_mode_uncertain",
                getattr(self._file_service, "binary_mode_uncertain", False),
            ):
                self._firmware_state_changed(
                    status="error", recovery_required=True,
                    error=(
                        "Printer communication is locked because transfer teardown "
                        "was not confirmed. Power-cycle the printer, then confirm "
                        "the reboot in RME settings. No further RME commands will be sent."
                    ),
                )
                self._disconnect_for_transport_recovery()
            raise

    def _set_partial_status(self, status, error=None):
        manifest = self._manifest_store.get()
        with self._state_lock:
            self._state["storage"]["partial"] = self._public_manifest(
                manifest, status=status, error=error,
                recovery_active=status in ("queued", "transferring", "discarding"),
            )
        self._persist_and_publish()

    def _defer_partial_transfer(self):
        """Retain recovery data without requiring the printer's USB drive."""
        if self._printer_transfer_active():
            raise FileServiceError("Stop the active transfer before deferring recovery")
        manifest = self._manifest_store.get() if self._manifest_store else None
        if not manifest:
            return
        manifest["status"] = "deferred"
        self._manifest_store.save(manifest)
        self._set_partial_status("deferred")

    def _start_partial_recovery(self, status, name, callback):
        """Replace a stale recovery worker without stranding its UI state."""
        with self._partial_action_lock:
            with self._partial_thread_lock:
                previous = self._partial_thread
            if previous and previous.is_alive():
                self._logger.warning(
                    "Replacing active partial-file recovery worker %s", previous.name
                )
                self._file_service.cancel()
                previous.join(timeout=3)
                if previous.is_alive():
                    # Keep controls enabled so another request can retry the
                    # cancellation after the underlying serial exchange wakes.
                    self._set_partial_status(
                        "interrupted",
                        "The previous recovery operation is still stopping; retry shortly",
                    )
                    raise FileServiceError(
                        "The previous partial-file recovery is still stopping; retry shortly"
                    )

            self._set_partial_status(status)

            def run():
                try:
                    callback()
                finally:
                    with self._partial_thread_lock:
                        if self._partial_thread is threading.current_thread():
                            self._partial_thread = None
                    manifest = self._manifest_store.get()
                    with self._state_lock:
                        partial = self._state["storage"].get("partial") or {}
                        active_status = partial.get("status") in (
                            "queued", "transferring", "discarding"
                        )
                    if manifest and active_status:
                        self._set_partial_status(
                            "interrupted",
                            "Partial-file recovery stopped before completing",
                        )

            worker = threading.Thread(target=run, name=name, daemon=True)
            with self._partial_thread_lock:
                self._partial_thread = worker
            worker.start()

    def _resume_partial_transfer(self):
        self._require_storage()
        manifest = self._manifest_store.get()
        if not manifest:
            raise FileServiceError("There is no interrupted RME upload to resume")

        def resume():
            try:
                progress = (
                    self._firmware_file_progress
                    if manifest.get("kind") == "firmware" else self._storage_progress
                )
                if manifest.get("kind") == "firmware":
                    self._firmware_state_changed(
                        status="starting", filename=manifest.get("source_name"),
                        size=int(manifest.get("size", 0)),
                        sha256=manifest.get("sha256"), error=None,
                    )
                self._write_file_with_manifest(
                    manifest["source_path"], manifest["remote_path"],
                    kind=manifest.get("kind", "file"), resume_manifest=manifest,
                    progress=progress,
                    finalizing=(
                        lambda: self._firmware_state_changed(
                            status="verifying", offset=int(manifest["size"]), progress=100
                        )
                    ) if manifest.get("kind") == "firmware" else None,
                )
                if manifest.get("kind") == "firmware":
                    self._confirm_completed_firmware_manifest(manifest)
                else:
                    self._set_storage_status("ready", progress=100, error=None)
                    self._defer(
                        self._refresh_storage_after_change,
                        self._parent_storage_path(manifest["remote_path"]),
                    )
            except Exception as exc:
                if "cancel" in str(exc).lower():
                    self._logger.info(
                        "RME partial upload resume stopped for a replacement action"
                    )
                else:
                    self._logger.exception("RME partial upload resume failed")
                if manifest.get("kind") == "firmware":
                    self._firmware_state_changed(status="error", error=str(exc))
                self._set_partial_status("interrupted", str(exc))

        self._start_partial_recovery(
            "queued", "rme-partial-resume", resume
        )

    def _discard_partial_transfer(self):
        self._require_storage()
        manifest = self._manifest_store.get()
        if not manifest:
            raise FileServiceError("There is no interrupted RME upload to discard")

        def discard():
            try:
                self._file_service.discard_partial(
                    manifest["remote_path"], manifest["size"], manifest["sha256"]
                )
                self._manifest_store.clear()
                try:
                    os.unlink(manifest["source_path"])
                except FileNotFoundError:
                    pass
                with self._state_lock:
                    self._state["storage"]["partial"] = None
                    if manifest.get("kind") == "firmware":
                        self._state["firmware"] = self._empty_state()["firmware"]
                self._persist_and_publish()
            except Exception as exc:
                if "cancel" in str(exc).lower():
                    self._logger.info(
                        "RME partial upload discard stopped for a replacement action"
                    )
                else:
                    self._logger.exception("RME partial upload discard failed")
                self._set_partial_status("interrupted", str(exc))

        self._start_partial_recovery(
            "discarding", "rme-partial-discard", discard
        )

    def _cleanup_named_partial(self, path):
        self._require_storage()
        if self._manifest_store.get():
            raise FileServiceError(
                "Resolve the known interrupted upload before orphan cleanup"
            )
        self._file_service.cleanup_orphan(path)
        self._set_storage_status("ready", progress=None, error=None)

    def _require_storage(self, suppress_print_active=False):
        """Validate FILE access, optionally treating an active print as deferral.

        Read-only capability and directory refreshes are automatic background
        maintenance. They must not surface an HTTP 409 merely because a user
        opens Settings while printing. Mutations and transfers retain the
        strict exception path.
        """
        if self._transport_recovery_required():
            raise FileServiceError("Printer reboot required before resuming or discarding an upload")
        with self._state_lock:
            connected = self._state["connected"] and self._state["supported"]
        if not connected or not self._file_service:
            raise FileServiceError("An RME printer is not connected")
        if self._uploader and self._uploader.busy:
            raise FileServiceError("Firmware staging is already using the serial transfer channel")
        if self._print_job_active():
            if suppress_print_active:
                self._logger.debug(
                    "Deferred automatic RME USB refresh while a print is active"
                )
                return False
            raise FileServiceError(
                "Printer USB transfers are unavailable while a print is active"
            )
        return True

    @staticmethod
    def _join_storage_path(directory, name):
        base = str(directory or "/").rstrip("/")
        return (base + "/" + str(name).lstrip("/")) if base else "/" + str(name).lstrip("/")

    @staticmethod
    def _parent_storage_path(path):
        parts = [part for part in str(path or "/").split("/") if part]
        return "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"

    def _set_storage_status(self, status, **changes):
        with self._state_lock:
            self._state["storage"].update(status=status, **changes)
        self._persist_and_publish()

    def _storage_progress(self, offset, size):
        now = time.monotonic()
        with self._state_lock:
            self._state["storage"].update(
                status="uploading", progress=round(offset * 100.0 / max(1, size), 2),
                error=None,
            )
        if now - self._last_storage_publish >= 0.25:
            self._last_storage_publish = now
            self._publish()

    def _initialize_storage(self):
        """Probe the exact FILE capability record exposed by current RME."""
        if not self._require_storage(suppress_print_active=True):
            return False
        self._set_storage_status("detecting", progress=None, error=None)
        try:
            caps = self._file_service.capabilities()
            caps = {key: value for key, value in caps.items() if key != "record"}
            with self._state_lock:
                self._state["storage"].update(supported=True, caps=caps)
            self._probe_interrupted_transfer()
            if getattr(
                self._file_service, "transport_mode_uncertain",
                getattr(self._file_service, "binary_mode_uncertain", False),
            ):
                return
            self._reconcile_firmware_stage()
            self._refresh_storage("/")
            self._refresh_native_storage_files()
        except Exception as exc:
            with self._state_lock:
                self._state["storage"].update(
                    supported=False, status="unsupported", progress=None, error=str(exc)
                )
            self._persist_and_publish()
        return True

    def _probe_interrupted_transfer(self):
        """Reopen and suspend a hidden partial to recover its committed offset."""
        manifest = self._manifest_store.get() if self._manifest_store else None
        if not manifest or manifest.get("status") == "deferred" or (self._partial_thread and self._partial_thread.is_alive()):
            return
        try:
            ready = self._file_service.probe_partial(
                manifest["remote_path"], manifest["size"], manifest["sha256"]
            )
            manifest["offset"] = int(ready.get("offset", 0))
            manifest["resumed"] = bool(int(ready.get("resumed", 0)))
            manifest["status"] = "interrupted"
            self._manifest_store.save(manifest)
            with self._state_lock:
                self._state["storage"]["partial"] = self._public_manifest(
                    manifest, status="interrupted"
                )
            self._persist_and_publish()
        except Exception as exc:
            self._logger.warning(
                "Could not inspect interrupted RME upload: %s", exc
            )
            self._set_partial_status("interrupted", str(exc))
            if getattr(
                self._file_service, "transport_mode_uncertain",
                getattr(self._file_service, "binary_mode_uncertain", False),
            ):
                self._firmware_state_changed(
                    status="error", recovery_required=True,
                    error=(
                        "Printer communication is locked because transfer teardown "
                        "was not confirmed. Power-cycle the printer, then confirm "
                        "the reboot in RME settings. No further RME commands will be sent."
                    ),
                )
                self._disconnect_for_transport_recovery()

    def _refresh_storage(self, path=None):
        """List one USB directory and publish browser-ready full paths."""
        if not self._require_storage(suppress_print_active=True):
            return False
        with self._state_lock:
            path = str(path if path is not None else self._state["storage"].get("path", "/"))
            self._state["storage"].update(status="listing", progress=None, error=None)
        self._publish()
        try:
            entries = self._file_service.list_directory(path)
            public = []
            for entry in entries:
                item = {key: value for key, value in entry.items() if key != "record"}
                item["path"] = self._join_storage_path(path, item["name"])
                public.append(item)
            public.sort(key=lambda item: (item.get("type") != "dir", str(item.get("name", "")).lower()))
            with self._state_lock:
                self._state["storage"].update(
                    supported=True, path=path or "/", entries=public, status="ready",
                    progress=None, error=None, updated=int(time.time()),
                )
            self._persist_and_publish()
        except Exception as exc:
            self._set_storage_status("error", progress=None, error=str(exc))
            raise
        return True

    def _storage_mutation(self, action, path, destination=None):
        """Apply a guarded USB action and refresh the affected directory."""
        self._require_storage()
        self._set_storage_status(action.lower(), progress=None, error=None)
        if action == "FLASH":
            self._arm_firmware_reconnect()
        try:
            self._file_service.mutate(action, path, destination)
            if action in ("PRINT", "FLASH"):
                self._set_storage_status(action.lower() + " queued", progress=None, error=None)
            else:
                refresh = self._parent_storage_path(path)
                self._refresh_storage(refresh)
                self._refresh_native_storage_files()
        except Exception as exc:
            if action == "FLASH":
                self._cancel_firmware_reconnect()
            self._set_storage_status("error", progress=None, error=str(exc))
            raise

    def _refresh_storage_after_change(self, directory):
        """Refresh both storage views without changing a completed transfer result."""
        try:
            self._refresh_storage(directory)
            self._refresh_native_storage_files()
        except Exception:
            self._logger.warning(
                "RME file transfer completed, but the follow-up USB listing failed",
                exc_info=True,
            )

    @staticmethod
    def _native_storage_extension(path):
        """Return the supported native Files-view category for one USB file."""
        extension = os.path.splitext(str(path))[1].lower()
        if extension in (".gcode", ".gco", ".bgcode"):
            return "machinecode"
        if extension in (".bbf", ".bin"):
            return "model"
        return None

    def _refresh_native_storage_files(self):
        """Coalesce native Files-view refreshes from UI and M20 polling."""
        if self._print_job_active():
            self._logger.debug(
                "Deferred automatic native file index refresh while a print is active"
            )
            return False
        if not self._native_refresh_lock.acquire(False):
            return
        try:
            return self._refresh_native_storage_files_locked()
        finally:
            self._native_refresh_lock.release()

    def _refresh_native_storage_files_locked(self):
        """Build the recursive RME USB index consumed by OctoPrint's Files UI."""
        if not self._require_storage(suppress_print_active=True):
            return False
        files = []
        visited = set()

        def walk(directory, depth=0):
            if depth > 24 or directory in visited:
                return
            visited.add(directory)
            for entry in self._file_service.list_directory(directory):
                full_path = self._join_storage_path(directory, entry.get("name", ""))
                if entry.get("type") == "dir":
                    walk(full_path, depth + 1)
                    continue
                category = self._native_storage_extension(full_path)
                if not category:
                    continue
                files.append({
                    "path": full_path.lstrip("/"),
                    "name": os.path.basename(full_path),
                    "size": max(0, int(entry.get("size", 0))),
                    # FILE LIST has no mtime, but OctoPrint's core Files
                    # templates require the date property to exist.
                    "date": None,
                    "category": category,
                })

        self._set_storage_status("indexing", progress=None, error=None)
        try:
            walk("/")
            files.sort(key=lambda item: item["path"].casefold())
            with self._state_lock:
                self._state["storage"].update(
                    native_files=files, status="ready", progress=None,
                    error=None, updated=int(time.time()),
                )
            self._persist_and_publish()
            updated_files = getattr(Events, "UPDATED_FILES", None)
            if updated_files and hasattr(self, "_event_bus"):
                self._event_bus.fire(updated_files, {"type": "printables"})
        except Exception as exc:
            self._set_storage_status("error", progress=None, error=str(exc))
            raise
        return True

    def _storage_delete_paths(self, paths, recursive=False):
        """Preflight a bounded, explicit USB selection; delete children first."""
        self._require_storage()
        if (not isinstance(paths, list) or not 1 <= len(paths) <= 200
                or type(recursive) is not bool):
            raise ValueError("Select 1–200 USB entries and an explicit folder deletion policy")

        def checked(path):
            if not isinstance(path, str) or "\\" in path:
                raise ValueError("Invalid USB path")
            parts = [part for part in path.split("/") if part]
            if not parts or any(part in (".", "..") for part in parts):
                raise ValueError("Deleting the USB root or parent paths is not allowed")
            if any(any(ord(c) < 32 for c in part) for part in parts):
                raise ValueError("Invalid USB path")
            for part in parts:
                lower = part.lower()
                if (lower.startswith("fwupd.") or lower.endswith((
                        ".rme-part", ".rme-meta", ".rme-tmp", ".rme-old",
                        ".rme-verified", ".rme-verified-tmp"))):
                    raise ValueError("Protected firmware/transfer files must use their dedicated cleanup action")
            return "/" + "/".join(parts)

        roots = sorted(set(checked(path) for path in paths), key=lambda path: (path.count("/"), path.casefold()))
        # Selecting a folder and one of its children must not delete twice.
        selected = []
        for path in roots:
            if not any(path.casefold().startswith(parent.casefold() + "/") for parent in selected):
                selected.append(path)
        plan, seen = [], set()

        def walk(path, depth=0):
            key = path.casefold()
            if depth > 24 or key in seen or len(seen) >= 1000:
                raise ValueError("Folder selection is too large or cyclic; delete smaller selections")
            seen.add(key)
            info = self._file_service.stat(path)
            if info.get("type") == "dir":
                children = self._file_service.list_directory(path)
                if children and not recursive:
                    raise ValueError("Folder is not empty; explicitly confirm deletion of its contents")
                for child in children:
                    name = child.get("name", "")
                    if not isinstance(name, str) or not name or "/" in name or "\\" in name:
                        raise ValueError("Invalid child name in printer directory listing")
                    walk(checked(path + "/" + name), depth + 1)
            elif info.get("type") != "file":
                raise ValueError("USB entry is missing or has an unsupported type")
            plan.append(path)

        # Complete validation before the first destructive command.
        for path in selected:
            walk(path)
        completed = 0
        try:
            for path in plan:
                self._require_storage()  # A new print must stop further deletions.
                self._file_service.mutate("DELETE", path)
                completed += 1
        except Exception as exc:
            self._set_storage_status("error", error="Deleted %d of %d entries; stopped: %s" % (completed, len(plan), exc))
            raise FileServiceError("Deleted %d of %d entries; stopped: %s" % (completed, len(plan), exc)) from exc
        self._refresh_storage(self._parent_storage_path(selected[0]))
        self._refresh_native_storage_files()

    def _delete_storage_download(self, job_id):
        """Remove exactly one completed Pi copy, never the printer source."""
        if not isinstance(job_id, str) or re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            raise ValueError("Invalid download identifier")
        with self._state_lock:
            downloads = self._state["storage"].get("downloads", [])
            item = next((entry for entry in downloads if entry.get("id") == job_id), None)
            if item is None or item.get("status") != "ready":
                raise ValueError("Completed Pi download not found")
            stored_name = item.get("stored_name", "")
            if (not stored_name.startswith(job_id + "--") or
                    os.path.basename(stored_name) != stored_name or "\\" in stored_name):
                raise ValueError("Invalid cached download filename")
            path = os.path.join(self._download_directory, stored_name)
            try:
                os.remove(path)
            except FileNotFoundError:
                pass  # Permit clearing a stale listing of an already removed copy.
            downloads[:] = [entry for entry in downloads if entry.get("id") != job_id]
            if (self._state["storage"].get("download") or {}).get("id") == job_id:
                self._state["storage"]["download"] = None
        self._persist_and_publish()

    def _start_storage_download(self, remote_path, target, request_id=None):
        """Queue one printer-to-Pi transfer and optionally hand it to a browser."""
        self._require_storage()
        target = str(target or "pi").lower()
        if target not in ("pi", "device"):
            raise ValueError("Download target must be pi or device")
        # Correlation only, never an authorization token. Each browser instance
        # owns its automatic save; shared/persisted snapshots are not actions.
        if request_id is not None and (not isinstance(request_id, str) or
                re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id) is None):
            raise ValueError("Invalid download request identifier")
        filename = secure_filename(
            os.path.basename(str(remote_path).replace("\\", "/").rstrip("/"))
        ) or "download.bin"
        job_id = uuid.uuid4().hex
        stored_name = job_id + "--" + filename
        job = {
            "id": job_id, "request_id": request_id, "path": str(remote_path), "name": filename,
            "stored_name": stored_name, "target": target, "status": "queued",
            "size": 0, "offset": 0, "progress": 0, "error": None,
            "updated": int(time.time()),
        }
        with self._state_lock:
            self._state["storage"]["download"] = dict(job)
            self._state["storage"].update(
                status="download queued", progress=0, error=None
            )
        self._persist_and_publish()

        def transfer():
            destination = os.path.join(self._download_directory, stored_name)

            def progress(offset, size):
                percentage = round(offset * 100.0 / max(1, size), 2)
                with self._state_lock:
                    current = self._state["storage"].get("download") or {}
                    if current.get("id") == job_id:
                        current.update(
                            status="downloading", offset=offset, size=size,
                            progress=percentage, updated=int(time.time()),
                        )
                        self._state["storage"].update(
                            status="downloading", progress=percentage, error=None
                        )
                now = time.monotonic()
                if now - self._last_storage_publish >= 0.25:
                    self._last_storage_publish = now
                    self._publish()

            try:
                metadata = self._file_service.download_file(
                    remote_path, destination, progress=progress
                )
                complete = dict(
                    job, status="ready", size=int(metadata.get("size", 0)),
                    offset=int(metadata.get("size", 0)), progress=100,
                    updated=int(time.time()),
                )
                with self._state_lock:
                    downloads = self._state["storage"].setdefault("downloads", [])
                    downloads[:] = [item for item in downloads if item.get("id") != job_id]
                    downloads.append(complete)
                    del downloads[:-20]
                    self._state["storage"]["download"] = complete
                    self._state["storage"].update(
                        status="ready", progress=100, error=None
                    )
                self._persist_and_publish()
            except Exception as exc:
                self._logger.exception("RME printer file download failed")
                with self._state_lock:
                    failed = dict(
                        job, status="error", error=str(exc),
                        updated=int(time.time()),
                    )
                    self._state["storage"]["download"] = failed
                    self._state["storage"].update(
                        status="error", progress=None, error=str(exc)
                    )
                self._persist_and_publish()

        threading.Thread(
            target=transfer, name="rme-storage-download", daemon=True
        ).start()
        return job

    def _native_connector_upload(self, connection, source, target, progress_callback=None):
        """Verified FILE uploads for 2.0's public printer-storage interface."""
        with self._state_lock:
            use_rme = (not self._stop.is_set() and self._state.get("connected")
                       and self._state.get("supported") and self._state["storage"].get("supported")
                       and self._state["storage"].get("caps", {}).get("write") == 1
                       and self._file_service is not None)
        if not use_rme:
            return NotImplemented
        from octoprint.printer import PrinterFilesUnavailableError

        def notify(**status):
            if callable(progress_callback):
                try:
                    progress_callback(**status)
                except Exception:
                    self._logger.exception("Printer upload progress callback failed")

        with self._state_lock:
            current = host_compat.current_connection(self._printer)[1]
            if current is not connection or self._print_job_active() or self._printer_transfer_active():
                notify(failed=True)
                raise PrinterFilesUnavailableError("RME printer upload requires an idle, current serial connection")
            # Reserve before starting the worker: print startup and competing
            # uploads must see ownership even before FILE BEGIN is transmitted.
            self._native_upload_active = True

        last_progress = [0.0]

        def progress(offset, size):
            self._storage_progress(offset, size)
            now = time.monotonic()
            if offset >= size or now - last_progress[0] >= 0.25:
                last_progress[0] = now
                notify(progress=int(offset * 100 / max(1, size)))

        def transfer():
            error = None
            try:
                if host_compat.current_connection(self._printer)[1] is not connection:
                    raise FileServiceError("Printer connection changed before upload")
                self._require_print_idle("Printer USB uploads")
                self._set_storage_status("uploading", progress=0, error=None)
                self._write_file_with_manifest(source, target, kind="file", progress=progress)
                self._set_storage_status("ready", progress=100, error=None)
            except Exception as exc:
                error = exc
                self._logger.exception("RME printer upload failed")
                self._set_storage_status("error", progress=None, error=str(exc))
            finally:
                with self._state_lock:
                    self._native_upload_active = False
            # The core's callback deletes its temporary source, so signal
            # terminal status exactly once and only after the writer finishes.
            notify(**({"failed":True} if error else {"done":True, "progress":100}))
            if not error:
                self._defer(self._refresh_storage_after_change, self._parent_storage_path(target))

        try:
            threading.Thread(target=transfer, name="rme-printer-upload", daemon=True).start()
        except Exception as exc:
            with self._state_lock:
                self._native_upload_active = False
            notify(failed=True)
            raise PrinterFilesUnavailableError("Could not start RME upload worker") from exc
        return target

    def sd_card_upload_hook(
        self, printer, filename, path, start_callback, success_callback,
        failure_callback, *args, **kwargs
    ):
        """Replace OctoPrint's line-based SD upload with verified RME FILE I/O.

        Returning a remote name tells OctoPrint that this plugin owns the
        transfer. Older RME builds without positively advertised FILE WRITE
        support return ``None`` and retain OctoPrint's normal M28/M29 path.
        """
        with self._state_lock:
            use_rme_file = bool(
                self._state.get("connected")
                and self._state.get("supported")
                and self._state["storage"].get("supported")
                and int(self._state["storage"].get("caps", {}).get("write", 0))
            )
        if not use_rme_file or not self._file_service:
            return None
        remote_name_factory = getattr(printer, "_get_free_remote_name", None)
        if not callable(remote_name_factory):
            modern, connection = host_compat.current_connection(printer)
            if modern and connection is not None and connection.connector == "serial":
                remote_name_factory = lambda name: connection.available_file_name("/", os.path.basename(name))
        if not callable(remote_name_factory):
            self._logger.warning("Cannot replace SD upload: OctoPrint remote-name helper is unavailable")
            return None
        remote_name = remote_name_factory(filename)
        if not remote_name:
            return None
        start_callback(filename, remote_name)
        if self._print_job_active():
            self._logger.warning(
                "Rejecting printer USB upload because a print is active"
            )
            failure_callback(filename, remote_name, 0)
            return remote_name

        def transfer():
            started = time.monotonic()
            try:
                self._set_storage_status("uploading", progress=0, error=None)
                self._write_file_with_manifest(
                    path, remote_name, kind="file", progress=self._storage_progress
                )
                self._set_storage_status("ready", progress=100, error=None)
                success_callback(filename, remote_name, time.monotonic() - started)
                self._defer(
                    self._refresh_storage_after_change,
                    self._parent_storage_path(remote_name),
                )
            except Exception as exc:
                self._logger.exception("RME SD-card upload failed")
                self._set_storage_status("error", progress=None, error=str(exc))
                failure_callback(filename, remote_name, time.monotonic() - started)

        threading.Thread(
            target=transfer, name="rme-sdcard-upload", daemon=True
        ).start()
        return remote_name

    # -- Firmware files stored on the Pi ----------------------------------

    def _start_release_task(self, asset_id=None, variant_override=None):
        """One bounded GitHub worker, never network I/O on the serial thread."""
        with self._state_lock:
            if not self._state["connected"] or not self._state["supported"]:
                raise ValueError("Connect an RME printer first")
            if self._release_lock.locked():
                if asset_id is None:
                    return
                raise ValueError("A GitHub firmware operation is already running")
            self._release_check_after = time.monotonic() + 6 * 3600
            if self._print_job_active():
                raise ValueError("Firmware downloads/checks are deferred until the printer is idle")
            running = dict(self._state["running_firmware"])
            configured = (self._settings.get(["firmware_variant"]) or "") if variant_override is None else variant_override
            if not isinstance(configured, str) or (configured and configured not in set(github_firmware.MODELS.values()) | {"mini-en-" + x for x in ("cs", "de", "es", "fr", "it", "ja", "pl", "uk")}):
                raise ValueError("Choose a supported exact printer variant")
            detected = github_firmware.variant_for(running.get("model"))
            variant = configured or detected
            if detected and configured and configured != detected and not (detected == "mini" and configured.startswith("mini-en-")):
                raise ValueError("Selected firmware variant does not match the connected printer")
            if not variant:
                self._state["firmware_releases"].update(status="unknown", error="Choose an exact firmware variant in settings; this firmware cannot identify itself yet.")
                self._publish()
                return
            generation = self._connection_generation
            asset = None
            if asset_id is not None:
                asset = next((dict(a) for a in self._state["firmware_releases"]["assets"] if a["id"] == asset_id and a["variant"] == variant), None)
                if not asset:
                    raise ValueError("Refresh the release list before downloading")
            if not self._release_lock.acquire(False):
                raise ValueError("A GitHub firmware operation is already running")
            self._state["firmware_releases"].update(status="downloading" if asset else "checking", error=None, progress=0, filename=None)
        self._publish()

        def work():
            try:
                if asset:
                    last = [0.0]
                    def progress(offset, size):
                        if self._stop.is_set():
                            raise ValueError("Plugin shutting down")
                        if time.monotonic() - last[0] >= 0.5:
                            last[0] = time.monotonic()
                            with self._state_lock:
                                if generation == self._connection_generation:
                                    self._state["firmware_releases"]["progress"] = int(offset * 100 / size)
                            self._publish()
                    filename = github_firmware.download(asset, self._firmware_directory, progress)
                    changes = dict(status="downloaded", filename=filename, progress=100)
                else:
                    token = self._settings.global_get(["plugins", "softwareupdate", "credentials", "github"])
                    assets = github_firmware.catalog(variant, running, token=token)
                    changes = dict(status="ready", assets=assets, checked=int(time.time()), variant=variant)
                with self._state_lock:
                    if generation == self._connection_generation:
                        self._state["firmware_releases"].update(changes)
            except Exception as exc:
                self._logger.warning("RME GitHub firmware operation failed: %s", exc)
                with self._state_lock:
                    if generation == self._connection_generation:
                        self._state["firmware_releases"].update(status="error", error=str(exc))
            finally:
                self._release_lock.release()
                self._publish()
        threading.Thread(target=work, name="rme-github-firmware", daemon=True).start()

    def _firmware_path(self, filename):
        safe = secure_filename(str(filename))
        if safe != filename or not safe.lower().endswith(".bbf"):
            raise ValueError("Invalid firmware filename")
        return os.path.join(self._firmware_directory, safe)

    def _list_firmware(self):
        result = []
        if not self._firmware_directory:
            return result
        for filename in sorted(os.listdir(self._firmware_directory), key=str.lower):
            if filename.lower().endswith(".bbf"):
                path = self._firmware_path(filename)
                try:
                    stat = os.stat(path)
                    result.append(
                        {
                            "name": filename,
                            "size": stat.st_size,
                            "modified": int(stat.st_mtime),
                        }
                    )
                except OSError:
                    continue
        return result

    def _start_firmware_upload(self, filename, flash_after_stage=False):
        """Stage a BBF through FILE on current firmware or legacy M998."""
        path = self._firmware_path(filename)
        if not os.path.isfile(path):
            raise UploadError("Firmware file was not found on the Pi")
        self._start_firmware_path(path, flash_after_stage=flash_after_stage)

    def _start_octoprint_firmware_upload(self, path, flash_after_stage=False):
        """Stage a BBF selected in OctoPrint's standard local Files list."""
        logical_path = str(path or "").replace("\\", "/").lstrip("/")
        if (
            not logical_path
            or not logical_path.lower().endswith(".bbf")
            or any(part in ("", ".", "..") for part in logical_path.split("/"))
        ):
            raise UploadError("Select a valid local .BBF firmware file")
        try:
            disk_path = self._file_manager.path_on_disk("local", logical_path)
        except Exception as exc:
            raise UploadError("OctoPrint firmware file was not found") from exc
        if not disk_path or not os.path.isfile(disk_path):
            raise UploadError("OctoPrint firmware file was not found")
        self._start_firmware_path(
            disk_path, flash_after_stage=flash_after_stage
        )

    def _start_firmware_path(self, path, flash_after_stage=False):
        """Start the guarded firmware workflow for one trusted local BBF."""
        self._require_print_idle("Firmware transfers")
        if not self._state.get("supported"):
            raise UploadError("The connected printer did not complete the RME handshake")
        if not str(path).lower().endswith(".bbf") or not os.path.isfile(path):
            raise UploadError("Firmware file was not found on the Pi")
        self._validate_firmware_path(path)
        metadata = firmware_metadata(path)
        self._firmware_verified_source = (path, metadata["sha256"])
        with self._firmware_action_lock:
            if self._manifest_store and self._manifest_store.get():
                raise UploadError(
                    "Resume or discard the interrupted printer upload first"
                )
            if self._uploader.busy or (
                self._firmware_file_thread and self._firmware_file_thread.is_alive()
            ):
                raise UploadError("A firmware transfer is already active")
            if self._flash_receipt_store:
                self._flash_receipt_store.clear()
            with self._state_lock:
                self._state["firmware"]["error"] = None
            with self._state_lock:
                caps = dict(self._state["storage"].get("caps") or {})
                file_supported = bool(
                    self._state["storage"].get("supported") and int(caps.get("write", 0))
                )
            # The current firmware contract requires FILE WRITE. Probe once if
            # the UI has not yet cached CAPS, then fail clearly instead of
            # silently dropping to the obsolete M998 upload protocol.
            if self._file_service and not file_supported:
                try:
                    probed = self._file_service.capabilities()
                    caps = {key: value for key, value in probed.items() if key != "record"}
                    file_supported = bool(int(caps.get("write", 0)))
                    with self._state_lock:
                        self._state["storage"].update(
                            supported=file_supported, caps=caps,
                            status="ready" if file_supported else "unsupported", error=None,
                        )
                except Exception as exc:
                    raise UploadError(
                        "The printer did not expose the current RME FILE protocol"
                    ) from exc
            if not file_supported:
                raise UploadError(
                    "The printer does not expose the current RME FILE write protocol"
                )
            with self._state_lock:
                self._state["firmware"]["flash_after_stage"] = bool(flash_after_stage)
            # ``write_file`` owns the same serialized operation lock as
            # directory listing and capability probes. Starting the worker
            # here lets a short UI refresh finish first instead of exposing
            # a transient HTTP 409 to the user.
            self._firmware_file_cancel.clear()
            self._firmware_state_changed(
                status="queued", filename=metadata["name"], size=metadata["size"],
                sha256=metadata["sha256"], offset=0, progress=0, error=None,
                staged_path=None,
            )
            self._firmware_file_thread = threading.Thread(
                target=self._run_file_firmware_upload,
                args=(path, metadata),
                name="rme-file-firmware-upload",
                daemon=True,
            )
            self._firmware_file_thread.start()

    def _validate_firmware_path(self, path):
        with self._state_lock:
            running = self._state.get("running_firmware") or {}
            detected = github_firmware.variant_for(running.get("model"))
            configured = self._settings.get(["firmware_variant"]) or ""
        if detected and configured and configured != detected and not (
                detected == "mini" and configured.startswith("mini-en-")):
            raise UploadError("Configured firmware variant does not match the connected printer")
        return validate_firmware_image(path, detected or configured)

    def _run_file_firmware_upload(self, path, metadata):
        """Stage and verify ``FWUPD.BBF`` through the current FILE service."""
        try:
            self._write_file_with_manifest(
                path,
                "FWUPD.BBF",
                kind="firmware",
                progress=self._firmware_file_progress,
                starting=lambda: self._firmware_state_changed(status="starting"),
                cancel_check=self._firmware_file_cancel.is_set,
                finalizing=lambda: self._firmware_state_changed(
                    status="verifying", offset=metadata["size"], progress=100
                ),
            )
            self._confirm_completed_firmware_manifest(metadata)
        except Exception as exc:
            self._logger.exception("RME FILE firmware transfer failed")
            recovery_required = bool(
                self._file_service
                and getattr(
                    self._file_service, "transport_mode_uncertain",
                    getattr(self._file_service, "binary_mode_uncertain", False),
                )
            )
            error = str(exc)
            if recovery_required:
                error = (
                    "Printer communication is locked because transfer teardown "
                    "was not confirmed. Power-cycle the printer, then confirm "
                    "the reboot in RME settings. No further RME commands will be sent."
                )
            self._firmware_state_changed(
                status="error", error=error,
                recovery_required=recovery_required,
            )
            if (
                recovery_required
                and self._printer
            ):
                # No ASCII command can repair a firmware receiver that did not
                # acknowledge the raw abort frame. Close OctoPrint's descriptor
                # so it cannot keep feeding line commands into raw mode. The
                # operator-facing error retains the required reconnect/power
                # cycle instruction.
                self._logger.error(
                    "Disconnecting after unconfirmed RME transfer teardown"
                )
                self._disconnect_for_transport_recovery()

    def _confirm_completed_firmware_manifest(self, metadata):
        """Require the authoritative protected candidate after FILE completion."""
        staged = self._file_service.firmware_status()
        if (
            not int(staged.get("candidate", 0))
            or int(staged.get("armed", 0))
            or str(staged.get("state", "")).lower() != "ready"
            or int(staged.get("size", -1)) != int(metadata["size"])
            or str(staged.get("sha256", "")).lower()
            != str(metadata["sha256"]).lower()
        ):
            raise FileServiceError(
                "Printer did not confirm the verified firmware candidate"
            )
        self._firmware_state_changed(
            status="ready", offset=metadata["size"], progress=100,
            staged_path="/usb/" + str(staged.get("path", "FWUPD.RME")).lstrip("/"),
        )

    def _clear_staged_firmware_state(self):
        """Forget only candidate/handoff state and stale firmware workflow."""
        with self._state_lock:
            if self._state["firmware"].get("status") in (
                "ready", "staged", "flash_queued", "flashing", "restarting"
            ):
                self._state["firmware"] = self._empty_state()["firmware"]
            workflow = self._state.get("workflow") or {}
            if workflow.get("workflow") == "firmware_update":
                self._state["workflow"] = None
                if (self._state.get("prompt") or {}).get("kind") == "firmware":
                    self._state["prompt"] = None

    def _apply_authoritative_firmware_locked(self, record):
        """Apply one current-firmware stage record while holding state lock."""
        candidate = bool(int(record.get("candidate", 0)))
        armed = bool(int(record.get("armed", 0)))
        printer_state = str(record.get("state", "idle")).lower()
        if not candidate:
            recovery_required = bool(
                self._state["firmware"].get("recovery_required")
            )
            if not recovery_required:
                self._state["firmware"] = self._empty_state()["firmware"]
                workflow = self._state.get("workflow") or {}
                if workflow.get("workflow") == "firmware_update":
                    self._state["workflow"] = None
                    if (self._state.get("prompt") or {}).get("kind") == "firmware":
                        self._state["prompt"] = None
            return False

        size = max(0, int(record.get("size", self._state["firmware"].get("size", 0))))
        path = str(record.get("path", "FWUPD.RME"))
        if armed or printer_state == "restarting":
            status = "restarting"
        elif printer_state == "validating":
            status = "verifying"
        else:
            status = "ready"
        verified = status == "ready"
        reported_offset = max(0, int(record.get("progress", size if verified else 0)))
        percent = (
            100 if verified else round(reported_offset * 100.0 / max(1, size), 2)
        )
        self._state["firmware"].update(
            status=status,
            size=size,
            offset=reported_offset,
            progress=percent,
            sha256=record.get("sha256", self._state["firmware"].get("sha256")),
            error=None,
            staged_path="/usb/" + path.lstrip("/"),
            reconnect_expected=(status == "restarting"),
            candidate=True,
            armed=armed,
            printer_stage_state=printer_state,
        )
        if status == "restarting":
            self._firmware_handoff_started_at = time.monotonic()
        return True

    def _reconcile_firmware_stage(self):
        """Refresh stage truth, using the authoritative current protocol."""
        # A session can be recovered in the middle of a print. Reopening its
        # event lease must not start a printer-storage transaction.
        if self._print_job_active():
            return False
        # SESSION can arrive before deferred FILE service initialization. The
        # storage initializer performs this reconciliation again once ready.
        if self._file_service is None:
            return False
        with self._firmware_action_lock:
            status = self._file_service.firmware_status()
            receipt = self._flash_receipt_store.get() if self._flash_receipt_store else None
            with self._state_lock:
                caps = dict(self._state["storage"].get("caps") or {})
                connected = self._state["connected"] and self._state["supported"]
                printer_uuid = self._firmware_printer_uuid
                connection_generation = self._connection_generation
            if (receipt and connected and not self._print_job_active()
                    and caps.get("firmware_guarded_unstage") == 1
                    and caps.get("firmware_running") == 1
                    and status.get("candidate") == 1 and status.get("armed") == 0):
                running = self._file_service.firmware_running()
                if (self._connection_generation == connection_generation
                        and self._firmware_printer_uuid == printer_uuid
                        and cleanup_matches(receipt, status, running, printer_uuid)):
                    # Firmware compares the complete candidate identity while
                    # holding its transfer latch. Replacements fail closed.
                    self._file_service.unstage_firmware(expected=receipt)
                    status = self._file_service.firmware_status()
                    if status.get("candidate") != 0:
                        raise FileServiceError("Post-flash cleanup was not confirmed")
                    self._logger.info("Removed verified installed firmware candidate after missing-marker handoff")
            if receipt and status.get("candidate") == 0 and status.get("armed") == 0:
                self._flash_receipt_store.clear()
        self._last_firmware_stage_check = time.monotonic()
        with self._state_lock:
            staged = self._apply_authoritative_firmware_locked(status)
        self._persist_and_publish()
        return staged

    def _unstage_firmware(self):
        """Delete the protected candidate and clear its durable UI state."""
        self._require_print_idle("Firmware actions")
        self._require_storage()
        with self._firmware_action_lock:
            if (self._uploader and self._uploader.busy) or (
                self._firmware_file_thread and self._firmware_file_thread.is_alive()
            ):
                raise UploadError("Cannot unstage firmware during a transfer")
            self._file_service.unstage_firmware()
            if self._flash_receipt_store:
                self._flash_receipt_store.clear()
            self._clear_staged_firmware_state()
            self._persist_and_publish()
            self._defer(self._refresh_storage_after_change, "/")

    def _firmware_file_progress(self, offset, size):
        self._firmware_state_changed(
            status="uploading", offset=offset,
            progress=round(offset * 100.0 / max(1, size), 2),
        )

    def _firmware_state_changed(self, **changes):
        status = changes.get("status")
        with self._state_lock:
            if self._state["firmware"].get("recovery_required"):
                # A canceled worker may finish after emergency recovery was
                # requested. Its cleanup cannot unlock an uncertain receiver.
                changes.pop("recovery_required", None)
            self._state["firmware"].update(changes)
            recovery_required = bool(
                self._state["firmware"].get("recovery_required")
            )
            flash_after_stage = bool(
                self._state["firmware"].get("flash_after_stage")
            )
            if status == "error":
                self._state["firmware"]["flash_after_stage"] = False
                error_to_clear = self._state["firmware"].get("error")
            else:
                error_to_clear = None
        now = time.monotonic()
        if status != "uploading" or now - self._last_fw_publish >= 0.5:
            self._last_fw_publish = now
            self._persist_and_publish()
        if status == "ready" and flash_after_stage and not recovery_required:
            self._defer(self._flash_after_verified_stage)
        elif status in ("ready", "error") and not recovery_required:
            self._defer(self._restore_session_after_upload)
        if error_to_clear and not recovery_required:
            timer = threading.Timer(
                30, self._clear_firmware_error, args=(error_to_clear,)
            )
            timer.daemon = True
            timer.start()

    def _clear_firmware_error(self, expected_error):
        """Dismiss only the unchanged terminal error from the latest transfer."""
        with self._state_lock:
            firmware = self._state["firmware"]
            if firmware.get("status") != "error" or firmware.get("error") != expected_error:
                return
            firmware.update(status="idle", error=None, progress=0, offset=0)
        self._persist_and_publish()

    def _flash_after_verified_stage(self):
        """Wait for the transfer worker to exit, then perform one-click flash."""
        deadline = time.monotonic() + 5
        while (
            (self._uploader and self._uploader.busy)
            or (self._firmware_file_thread and self._firmware_file_thread.is_alive())
        ) and time.monotonic() < deadline:
            time.sleep(0.05)
        if (self._uploader and self._uploader.busy) or (
            self._firmware_file_thread and self._firmware_file_thread.is_alive()
        ):
            self._firmware_state_changed(
                status="error",
                error="Verified transfer did not finish cleanly; automatic flash was stopped",
            )
            return
        with self._state_lock:
            requested = bool(self._state["firmware"].get("flash_after_stage"))
            staged = self._state["firmware"].get("status") == "ready"
            self._state["firmware"]["flash_after_stage"] = False
        if requested and staged:
            try:
                self._flash_firmware()
            except UploadError as exc:
                self._firmware_state_changed(status="error", error=str(exc), flash_after_stage=False)

    def _restore_session_after_upload(self):
        # The event lease normally expires during a long M998 transfer because
        # generic keepalive acknowledgements must not be interleaved with its
        # strict request/response exchange.
        deadline = time.monotonic() + 5
        while (
            (self._uploader and self._uploader.busy)
            or (self._firmware_file_thread and self._firmware_file_thread.is_alive())
        ) and time.monotonic() < deadline:
            time.sleep(0.05)
        with self._state_lock:
            should_open = self._state["connected"] and self._state["supported"]
        if should_open:
            self._open_session()

    def _validate_staged_firmware(self):
        with self._state_lock:
            if self._state["firmware"].get("status") not in ("ready", "staged"):
                raise UploadError("Upload and verify firmware on the printer before flashing")
            staged_sha = self._state["firmware"].get("sha256")
            filename = self._state["firmware"].get("filename")
        verified = self._firmware_verified_source
        path = verified[0] if verified and verified[1] == staged_sha else (
            self._firmware_path(filename) if filename else None
        )
        if not path or not staged_sha or not os.path.isfile(path):
            raise UploadError("Restage a compatible BBF before flashing; staged image identity is unavailable")
        identity = self._validate_firmware_path(path)
        metadata = firmware_metadata(path)
        if metadata["sha256"] != staged_sha:
            raise UploadError("Local BBF no longer matches the verified printer candidate; restage it")
        return dict(identity, size=metadata["size"], sha256=staged_sha)

    def _record_flash_receipt(self, identity):
        if self._flash_receipt_store is None:
            raise UploadError("Firmware handoff persistence is not ready")
        with self._state_lock:
            running = dict(self._state["running_firmware"])
        receipt = dict(identity, schema=1, model=running.get("model"),
                       printer_uuid=self._firmware_printer_uuid,
                       previous_application_sha256=running.get("sha256"))
        try:
            self._flash_receipt_store.save(receipt)
        except OSError as exc:
            raise UploadError("Could not persist firmware handoff; flash was not started") from exc

    def _flash_firmware(self):
        with self._firmware_action_lock:
            return self._flash_firmware_locked()

    def _flash_firmware_locked(self):
        self._require_print_idle("Firmware flashing")
        identity = self._validate_staged_firmware()
        self._record_flash_receipt(identity)
        self._arm_firmware_reconnect()
        try:
            self._file_service.mutate("FLASH", "FWUPD.RME")
        except FileServiceError as exc:
            # A firmware handoff intentionally removes the USB serial device.
            # Older builds can disappear after accepting FLASH but before the
            # final line acknowledgement reaches OctoPrint. During the bounded
            # update-only reconnect window that disconnect is success, not an
            # HTTP 409 command failure.
            if "disconnected" in str(exc).lower() and self._firmware_reconnect_pending():
                self._logger.info(
                    "Printer disconnected during confirmed firmware handoff; "
                    "continuing update reconnect"
                )
                with self._state_lock:
                    self._state["firmware"].update(
                        status="restarting", error=None,
                        flash_after_stage=False, reconnect_expected=True,
                        candidate=True, armed=True,
                        printer_stage_state="restarting",
                    )
                    self._firmware_handoff_started_at = time.monotonic()
                self._persist_and_publish()
                self._begin_firmware_reconnect()
                return
            self._cancel_firmware_reconnect()
            raise
        except Exception:
            self._cancel_firmware_reconnect()
            raise
        with self._state_lock:
            self._state["firmware"].update(
                status="flash_queued", error=None, flash_after_stage=False,
                reconnect_expected=False,
            )
            self._firmware_handoff_started_at = time.monotonic()
        self._persist_and_publish()

    def _delete_firmware(self, filename):
        """Remove one explicitly selected BBF from the plugin's Pi storage."""
        self._delete_firmware_copies([filename])

    def _delete_firmware_copies(self, filenames):
        """Delete only the browser-confirmed snapshot of local BBF copies."""
        self._require_print_idle("Firmware actions")
        if not isinstance(filenames, list) or not filenames or not all(
            isinstance(name, str) for name in filenames
        ):
            raise ValueError("Select firmware filenames to delete")
        with self._firmware_action_lock:
            if (self._uploader and self._uploader.busy) or (
                self._firmware_file_thread and self._firmware_file_thread.is_alive()
            ) or self._state["firmware"].get("status") in (
                "queued", "starting", "uploading", "verifying", "canceling",
                "flash_queued", "flashing", "restarting",
            ):
                raise UploadError("Cannot delete firmware during a transfer")
            if not self._release_lock.acquire(False):
                raise UploadError("Cannot delete firmware during a release operation")
            try:
                # Validate every target before removing anything. Never recurse,
                # expand wildcards, or delete files added after confirmation.
                paths = [self._firmware_path(name) for name in dict.fromkeys(filenames)]
                if any(not os.path.isfile(path) or os.path.islink(path) for path in paths):
                    raise ValueError("Firmware selection changed; refresh before deleting")
                for path in paths:
                    os.unlink(path)
                    self._logger.info("Deleted Pi firmware copy %s", os.path.basename(path))
            finally:
                self._release_lock.release()

    # -- State publication --------------------------------------------------

    def _persistent_snapshot(self):
        """Return refresh/restart-critical state, excluding ephemeral connection data."""
        with self._state_lock:
            snapshot = copy.deepcopy(
                {key: self._state[key] for key in (
                    "machine", "toolmap", "spoolmanager",
                    "loaded_filaments", "active_tool", "internal_spools", "stats",
                )}
            )
            firmware = copy.deepcopy(self._state["firmware"])
            if (
                firmware.get("status") != "ready"
                and not firmware.get("recovery_required")
            ):
                firmware = self._empty_state()["firmware"]
            if not firmware.get("recovery_required"):
                firmware["error"] = None
            firmware["flash_after_stage"] = False
            snapshot["firmware"] = firmware
            return snapshot

    def _public_state(self):
        with self._state_lock:
            result = copy.deepcopy(self._state)
            self._snapshot_revision += 1
            result["_snapshot"] = {
                "epoch": self._snapshot_epoch, "revision": self._snapshot_revision,
            }
        # The built-in database is implementation state, not a second live
        # provider. Keep it private so an external provider cannot appear to be
        # running alongside SpoolManager or Spoolman in API/UI snapshots.
        result.pop("internal_spools", None)
        result["firmware_files"] = self._list_firmware()
        return result

    def _persist_and_publish(self):
        if self._store:
            self._store.request_save()
        self._publish()

    def _schedule_publish(self, delay=0.075):
        """Coalesce serial bursts into one persisted WebSocket snapshot.

        A stats response or five-tool filament report arrives as several lines.
        Publishing each line used to create one thread, JSON copy, state write,
        and browser redraw per record. A short timer keeps the receive hook
        non-blocking while publishing the complete burst as one snapshot.
        """
        with self._publish_timer_lock:
            if self._publish_timer is not None:
                return

            def publish_once():
                with self._publish_timer_lock:
                    self._publish_timer = None
                if self._stop.is_set():
                    return
                try:
                    self._persist_and_publish()
                except Exception:
                    self._logger.exception("Deferred RME state publication failed")

            self._publish_timer = threading.Timer(delay, publish_once)
            self._publish_timer.daemon = True
            self._publish_timer.start()

    def _publish(self):
        """Send one authoritative snapshot to every currently open OctoPrint UI."""
        if hasattr(self, "_plugin_manager"):
            self._plugin_manager.send_plugin_message(self._identifier, self._public_state())

    def _defer(self, callback, *args):
        """Keep serial/event callbacks non-blocking while retaining error logging."""
        def run():
            try:
                callback(*args)
            except Exception:
                self._logger.exception("Deferred RME task failed")

        threading.Thread(target=run, daemon=True).start()


__plugin_name__ = "RME Compatibility"
__plugin_pythoncompat__ = ">=3.8,<4"
__plugin_implementation__ = RmeCompatibilityPlugin()
__plugin_hooks__ = {
    "octoprint.server.sockjs.emit": __plugin_implementation__.sockjs_emit_hook,
    "octoprint.comm.protocol.action": __plugin_implementation__.action_command_hook,
    "octoprint.comm.protocol.atcommand.sending": __plugin_implementation__.atcommand_sending_hook,
    "octoprint.comm.protocol.atcommand.queuing": (__plugin_implementation__.object_atcommand_queuing_hook, 0),
    "octoprint.comm.protocol.gcode.received": __plugin_implementation__.gcode_received_hook,
    "octoprint.comm.protocol.gcode.queuing": (__plugin_implementation__.gcode_queuing_hook, 1),
    "octoprint.comm.protocol.gcode.sent": __plugin_implementation__.gcode_sent_hook,
    "octoprint.comm.protocol.scripts": (__plugin_implementation__.gcode_script_hook, 1),
    "octoprint.filemanager.extension_tree": __plugin_implementation__.file_extension_hook,
    "octoprint.server.http.bodysize": __plugin_implementation__.bodysize_hook,
    "octoprint.plugin.softwareupdate.check_config": __plugin_implementation__.get_update_information,
    "octoprint.printer.sdcardupload": __plugin_implementation__.sd_card_upload_hook,
}
