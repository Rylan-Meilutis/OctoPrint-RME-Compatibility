"""Run separately in the real OctoPrint environment, without serial hardware."""
import logging
import queue
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock
from octoprint.util import CountedEvent
from core_compat import MachineCom, PrintingGcodeFileInformation, QueueMarker, SendQueueMarker
from octoprint.filemanager.storage import LocalFileStorage
from octoprint_rme_compatibility.plugin import RmeCompatibilityPlugin


class RealControlStartup(unittest.TestCase):
    def test_failed_abort_and_boundary_cleanup_preserve_foreign_core_holds(self):
        for foreign in (0, 1):
            with self.subTest(foreign=foreign):
                c = MachineCom.__new__(MachineCom)
                c.close = Mock()
                c._job_on_hold = CountedEvent()
                c._continue_sending = Mock()
                for _ in range(2 + foreign):
                    c.set_job_on_hold(True)
                p = RmeCompatibilityPlugin()
                p._logger = logging.getLogger(__name__)
                p._printer = types.SimpleNamespace(set_job_on_hold=c.set_job_on_hold)
                p._state.update(supported=True, connected=True)
                p._toolmap_hold_active = True
                p._startup_preparation_id = 42
                p._toolmap_review_prompt = dict(review_id=17)
                closing_owner = Mock()
                closing_owner.set_job_on_hold.side_effect = RuntimeError('closing owner')
                p._startup_boundary_holds = {object(): closing_owner, object(): c}
                p._send_priority_services = Mock(side_effect=RuntimeError('closed transport'))
                p._persist_and_publish = Mock()
                p._release_toolmap_hold()
                self.assertEqual(foreign, c._job_on_hold.counter)
                self.assertEqual(0 if foreign else 1, c._continue_sending.call_count)
                self.assertEqual(2, p._send_priority_services.call_count)
                p._release_toolmap_hold()
                self.assertEqual(foreign, c._job_on_hold.counter, 'cleanup must be idempotent')

    def test_terminal_cancel_drains_suppressed_script_to_core_marker(self):
        for pending_command in (False, True):
            with self.subTest(pending_command=pending_command):
                c = MachineCom.__new__(MachineCom)
                c.close = Mock()
                c._state = c.STATE_CANCELLING
                c._monitoring_active = True
                c._send_queue_active = True
                c._currentFile = types.SimpleNamespace(done=True)
                c._jobLock = threading.RLock()
                c._job_on_hold = CountedEvent()
                c._send_queue = queue.Queue()
                c._job_queue = queue.Queue()
                c._send_from_command_queue = Mock(return_value=False)
                c._cancel_preparation_done = Mock(side_effect=AssertionError('cancel callback already ran'))
                c._changeState = lambda state: setattr(c, '_state', state)
                p = RmeCompatibilityPlugin()
                p._logger = logging.getLogger(__name__)
                p._rme_comm = c
                p._printer = types.SimpleNamespace(get_state_id=lambda: 'CANCELLING' if c._state == c.STATE_CANCELLING else 'OPERATIONAL')
                p._state.update(supported=True, connected=True)
                record = dict(printer_state='IDLE', pause_phase='none')
                p._state['session'].update(active=True, **record)
                p._skip_cancel_script = True
                marker = SendQueueMarker(lambda: c._changeState(c.STATE_OPERATIONAL))
                tags = {'source:job', 'script:afterPrintCancelled'}
                for cmd in ('M104 S0', 'M140 S0', 'M107'):
                    c._job_queue.put((cmd, None, None, tags))
                if pending_command:
                    c._job_queue.put(('M400', None, None, {'source:job'}))
                c._job_queue.put((marker, None, None, {'source:job'}))
                def enqueue(command, cmd_type=None, on_sent=None, tags=None):
                    if isinstance(command, QueueMarker):
                        c._send_queue.put(command)
                        return True
                    result = p.gcode_queuing_hook(c, 'queuing', command, cmd_type, command.split()[0], tags=tags)
                    if result == (None,):
                        return False
                    c._send_queue.put(command)
                    return True
                c._sendCommand = enqueue
                # Actual core stops after dropping one suppressed job command.
                c._continue_sending()
                self.assertEqual(0, c._send_queue.qsize())
                self.assertGreater(c._job_queue.qsize(), 0)
                before = c._job_queue.qsize()
                c._job_on_hold.set()
                p._reconcile_printer_pause(record)
                self.assertEqual(before, c._job_queue.qsize(), 'foreign holds must not be released')
                c._job_on_hold.clear()
                p._state['session']['printer_state'] = 'PRINTING'
                p._reconcile_printer_pause(record)
                self.assertEqual(before, c._job_queue.qsize(), 'stale terminal snapshots cannot drain a queue')
                p._state['session']['printer_state'] = 'IDLE'
                p._reconcile_printer_pause(record)
                self.assertEqual(1, c._send_queue.qsize())
                self.assertEqual(c.STATE_CANCELLING, c._state)
                queued = c._send_queue.get_nowait()
                if pending_command:
                    self.assertEqual('M400', queued)
                    self.assertEqual(1, c._job_queue.qsize(), 'must not skip the real command/ACK')
                    c._continue_sending() # ordinary core ACK advancement
                    queued = c._send_queue.get_nowait()
                self.assertIs(marker, queued)
                queued.run()
                self.assertEqual(c.STATE_OPERATIONAL, c._state)
                c._cancel_preparation_done.assert_not_called()

    def test_starting_keepalive_bypasses_blocked_numbered_fifo(self):
        c = MachineCom.__new__(MachineCom)
        c.close = Mock()
        c._state = c.STATE_STARTING
        c._sendingLock = threading.RLock()
        c._serial_encoding = 'ascii'
        c._use_up_clear = Mock(return_value=False)
        c._continue_sending = Mock()
        c._do_send = Mock(side_effect=AssertionError('must not consume a job line'))
        wire = []
        clock = [0]
        expires = [30]
        def raw_send(command):
            self.assertLess(clock[0], expires[0], 'firmware lease expired')
            wire.append(command)
            expires[0] = clock[0] + 30
        c._do_send_without_checksum = raw_send
        p = RmeCompatibilityPlugin()
        p._logger = logging.getLogger(__name__)
        p._state.update(supported=True, connected=True)
        p._printer = types.SimpleNamespace(get_state_id=lambda: 'STARTING')
        p._printer.commands = lambda command, **kw: p.gcode_queuing_hook(c, 'queuing', command, None, None, tags=kw['tags'])
        p._send_command = Mock(side_effect=AssertionError('ordinary queue is held by PREPARE'))
        for _ in range(7):  # More than two 30-second lease periods.
            clock[0] += 10
            p._send_session_command('@RME SESSION KEEPALIVE')
        self.assertEqual([b'@RME SESSION KEEPALIVE'] * 7, wire)

    def test_firmware_stopped_cancel_completes_core_callback_while_filtering(self):
        c = MachineCom.__new__(MachineCom)
        c.close = Mock()
        c._state = c.STATE_CANCELLING
        c._currentFile = types.SimpleNamespace(done=False)
        c._action_users_mutex = threading.Lock()
        c._action_users = {'cancel': 'operator'}
        c._cancel_mutex = threading.Lock()
        c._cancel_position_timer = Mock()
        c._recordFilePosition = Mock()
        c._callback = types.SimpleNamespace(on_comm_print_job_cancelled=Mock())
        markers = []
        c.sendCommand = lambda command, **kwargs: markers.append(command)
        c._continue_sending = Mock()
        c._changeState = lambda state: setattr(c, '_state', state)
        p = RmeCompatibilityPlugin()
        p._logger = logging.getLogger(__name__)
        p._rme_comm = c
        p._printer = types.SimpleNamespace(get_state_id=lambda: 'CANCELLING' if c._state == c.STATE_CANCELLING else 'OPERATIONAL')
        p._state.update(supported=True, connected=True, workflow={'workflow': 'filtration', 'phase': 'post_print', 'state': 'active'})
        record = dict(printer_state='STOPPED', pause_phase='none')
        p._state['session'].update(active=True, **record)
        # The original regression was before reconciliation: session polling
        # entered the ordinary ACK-blocked queue during CANCELLING, so the
        # terminal snapshot could never arrive while the result screen stayed.
        p._send_command = Mock(side_effect=AssertionError('normal queue blocked by missing job ACK'))
        wire = []
        c._sendingLock = threading.RLock()
        c._serial_encoding = 'ascii'
        c._use_up_clear = Mock(return_value=False)
        c._do_send = Mock(side_effect=AssertionError('must not consume job line'))
        c._do_send_without_checksum = wire.append
        p._printer.commands = lambda command, **kw: p.gcode_queuing_hook(c, 'queuing', command, None, None, tags=kw['tags'])
        p._send_session_command('@RME SESSION KEEPALIVE')
        self.assertEqual([b'@RME SESSION KEEPALIVE'], wire)
        p._reconcile_printer_pause(record)
        self.assertTrue(c._currentFile.done)
        c._callback.on_comm_print_job_cancelled.assert_called_once_with(user='operator')
        self.assertEqual(c.STATE_CANCELLING, c._state) # No forced state change / fake ACK.
        self.assertEqual(1, len(markers))
        markers[0].run()
        self.assertEqual(c.STATE_OPERATIONAL, c._state)
        self.assertEqual('active', p._state['workflow']['state'])

    def test_real_start_with_suppressed_scripts_and_delayed_events_holds_before_file(self):
        for opted_out, checks in ((False, False), (True, False), (False, True)):
            with self.subTest(opted_out=opted_out, checks=checks), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'part.gcode'
                path.write_text(('@pause\n; skip_validation\n; skip-rme-toolmapping\n' if opted_out else
                                 '; filament_type = ASA;ASA\n; total toolchanges = 45\n'
                                 'M862.4 P9.2.0\nM75\nG28 XY\nM870 C\n'))
                p = RmeCompatibilityPlugin()
                p._logger = logging.getLogger(__name__)
                p._settings = Mock()
                p._settings.get.return_value = None
                p._settings.get_boolean.return_value = True
                p._settings.get_int.return_value = 0
                p._state.update(supported=True, connected=True, machine={'logical_tools': 2})
                p._state['session']['tool_review'] = 1
                if checks:
                    p._state['session'].update(preflight=1, wastebin=1, serial_prepare=1)
                    p._startup_exchange = Mock(return_value=True)
                p._file_manager = types.SimpleNamespace(
                    path_in_storage=lambda origin, name: Path(name).name,
                    path_on_disk=lambda origin, name: str(path))
                p._persist_and_publish = Mock()
                deferred = []
                p._defer = lambda callback, *args: deferred.append((callback, args))
                p._prepare_mesh_area = Mock()
                p._prepare_chamber_job = lambda: setattr(p, '_chamber_job_command', '@RME CHAMBER JOB allow_cooling=0')
                p._prepare_completion_move = Mock()
                c = MachineCom.__new__(MachineCom)
                c.close = Mock()  # No transport/thread lifecycle in this harness.
                c._emergency_commands = set()
                c._trigger_error = Mock(side_effect=AssertionError('Unexpected connector error'))
                c._state = c.STATE_OPERATIONAL
                c._currentFile = PrintingGcodeFileInformation(str(path))
                c._jobLock = threading.RLock()
                c._job_on_hold = CountedEvent()
                c._job_queue = queue.Queue()
                c._send_queue = queue.Queue()
                c._monitoring_active = True
                c._send_queue_active = True
                c._heating = False
                c._logger = logging.getLogger(__name__)
                c._changeState = lambda state: setattr(c, '_state', state)
                c.isSdFileSelected = lambda: False
                c.isSdPrinting = lambda: False
                c._send_from_command_queue = lambda: False
                c._callback = types.SimpleNamespace(on_comm_print_job_started=lambda **kw: None,
                                                     on_comm_progress=lambda: None)
                # Use real startPrint, resetLineNumbers, sendCommand, counted
                # hold and queue selection. Only the physical serial enqueue
                # is replaced; the same hook receives the real start tags.
                def enqueue(command, cmd_type=None, on_sent=None, tags=None):
                    if not isinstance(command, QueueMarker):
                        result = p.gcode_queuing_hook(c, 'queuing', command, cmd_type,
                                                     str(command).split()[0], tags=tags)
                        self.assertIsNone(result)
                    c._send_queue.put(command)
                    return True
                c._sendCommand = enqueue
                p._rme_comm = c
                p._printer = types.SimpleNamespace(
                    set_job_on_hold=c.set_job_on_hold,
                    is_operational=c.isOperational,
                    commands=lambda commands, **kw: [c.sendCommand(cmd) for cmd in commands],
                    get_current_data=lambda: {'job': {'file': {'origin': 'local', 'path': path.name}}})
                try:
                    c.startPrint()
                    self.assertTrue(c.job_on_hold)
                    self.assertEqual(c._currentFile.getFilepos(), 0)
                    # The sending hook returns before the worker runs: it must
                    # not wait on a preparation worker holding another lock.
                    callback, args = deferred.pop(0)
                    callback(*args)
                    sent = list(c._send_queue.queue)
                    if checks:
                        job = p._serial_preview['id']
                        self.assertIn(f'@RME PREFLIGHT BEGIN id={job} count=1 used=3 mapping=1 changes=45', sent)
                        self.assertFalse(any(str(cmd).startswith('@RME REVIEW') for cmd in sent))
                        for state in ('loading', 'warning', 'bucket', 'parking', 'empty'):
                            p._handle_preflight(dict(record='preflight', id=job, state=state, next=0,
                                                     fill=85, capacity=100, projected=23, threshold=90))
                            self.assertEqual(c._job_on_hold.counter, 1)
                            self.assertEqual(c._currentFile.getFilepos(), 0)
                            self.assertNotIn('M75', list(c._send_queue.queue))
                        p._handle_preflight(dict(record='preflight', id=job, state='ready'))
                        sent = list(c._send_queue.queue)
                        self.assertIn(f'@RME PREFLIGHT LINE id={job} n=0 data=M862.4%20P9.2.0', sent)
                        p._startup_exchange.assert_not_called()
                    if opted_out:
                        self.assertFalse(c.job_on_hold)
                        self.assertEqual(sent, ['M110 N0'])
                    else:
                        self.assertTrue(c.job_on_hold)
                        self.assertTrue(any(str(cmd).startswith('@RME REVIEW BEGIN') for cmd in sent))
                        self.assertTrue(any(str(cmd).startswith('@RME REVIEW SHOW') for cmd in sent))
                        self.assertIn('M110 N0', sent)
                        self.assertNotIn('M75', sent)
                        self.assertNotIn('G28 XY', sent)
                        self.assertNotIn('M870 C', sent)
                        self.assertEqual(c._currentFile.getFilepos(), 0)
                        # Draining the control commands still cannot read the
                        # file or its state-changing start marker while held.
                        while not c._send_queue.empty():
                            c._send_queue.get_nowait()
                        self.assertFalse(c._continue_sending())
                        self.assertEqual(c._currentFile.getFilepos(), 0)
                        prompt = p._state['prompt']
                        p.on_event('PrintStarted', {'origin': 'local', 'path': path.name})
                        self.assertIs(prompt, p._state['prompt'])
                        self.assertEqual(c._job_on_hold.counter, 1)
                        p._state['loaded_filaments'] = [{'tool': 0, 'material': 'ASA'}, {'tool': 1, 'material': 'ASA'}]
                        p._configure_validator_mapping = Mock()
                        review_id = prompt['review_id']
                        p._handle_tool_review(dict(id=review_id, state='submitted', revision=7,
                                                  mapping='0,1', enabled=0, joins='none'))
                        self.assertTrue(c.job_on_hold)
                        self.assertNotIn('M75', list(c._send_queue.queue))
                        p._handle_tool_review(dict(id=review_id, state='complete', revision=7))
                        self.assertFalse(c.job_on_hold)
                        self.assertIn('M75', list(c._send_queue.queue))
                        self.assertNotIn('G28 XY', list(c._send_queue.queue))
                        if checks:
                            self.assertEqual([item.args for item in p._startup_exchange.call_args_list],
                                             [('PREPARE', job), ('RELEASE', job)])
                        p._settings.save.assert_not_called()
                finally:
                    c._currentFile.close()

    def test_real_connector_start_token_changes_for_repeated_same_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'part.gcode'
            path.write_text('G28\nT1\n')
            selected = PrintingGcodeFileInformation(str(path))
            comm = types.SimpleNamespace(_currentFile=selected)
            plugin = RmeCompatibilityPlugin()
            self.assertIsNone(plugin._print_start_token(comm))
            selected.start()
            first = plugin._print_start_token(comm)
            self.assertIsNotNone(first)
            self.assertEqual(first, plugin._print_start_token(comm))
            selected.close()
            selected.start()
            self.assertNotEqual(first, plugin._print_start_token(comm))
            selected.close()

    def test_real_selected_file_overrides_stale_ui_control_and_print_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = LocalFileStorage(directory)
            control = Path(storage.path_on_disk('control.gcode'))
            real = Path(storage.path_on_disk('real.gcode'))
            control.write_text('@pause\n; skip_validation\n; skip-rme-toolmapping\n')
            real.write_text('G28\nT1\nG1 X100 E1\n')
            plugin = RmeCompatibilityPlugin()
            plugin._logger = logging.getLogger(__name__)
            plugin._file_manager = types.SimpleNamespace(
                path_in_storage=lambda origin, path: storage.path_in_storage(path),
                path_on_disk=lambda origin, path: storage.path_on_disk(path))
            for selected, stale, executable in ((control, real, False), (real, control, True)):
                with self.subTest(selected=selected.name):
                    comm = types.SimpleNamespace(_currentFile=PrintingGcodeFileInformation(str(selected)))
                    plugin._printer = types.SimpleNamespace(get_current_data=lambda: {
                        'job': {'file': {'origin': 'local', 'path': stale.name}}})
                    plugin._preflight_file_info = plugin._startup_file_info(comm)
                    self.assertEqual(selected.name, plugin._preflight_file_info['path'])
                    self.assertEqual(executable, plugin._selected_job_has_executable_gcode())


if __name__ == '__main__':
    unittest.main()
