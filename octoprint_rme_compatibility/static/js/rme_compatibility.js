$(function () {
    // Read-only firmware state: never write a browser slider value into it.
    ko.bindingHandlers.rmeLightState = {
        update: function (element, valueAccessor) { element.value = ko.unwrap(valueAccessor()); }
    };
    function RmeCompatibilityViewModel(parameters) {
        var self = this;
        self.settings = parameters[0];
        if (typeof RmeUiPerformance !== "undefined") {
            RmeUiPerformance.installStableProfileUpdates(self.settings.printerProfiles, ko);
        }
        self.loginState = parameters[1];
        self.printerState = parameters[2];
        self.installPauseConfirmation = function () {
            var controls = self.printerState;
            if (controls._rmePauseConfirmation) return;
            controls._rmePauseConfirmation = true;
            ["pause", "onlyPause"].forEach(function (name) {
                var original = controls[name];
                if (typeof original !== "function") return;
                controls[name] = function () {
                    var context = this, args = arguments;
                    if (!self.state().supported || (name === "pause" && ko.unwrap(controls.isPaused))) {
                        return original.apply(context, args);
                    }
                    var proceed = function () { original.apply(context, args); };
                    if (typeof showConfirmationDialog === "function") {
                        showConfirmationDialog({message: gettext("Pause this print?"),
                            cancel: gettext("No, continue the print"),
                            proceed: gettext("Yes, pause the print"), onproceed: proceed});
                    } else if (window.confirm(gettext("Pause this print?"))) {
                        proceed();
                    }
                };
            });
        };
        self.files = parameters[3];
        var materialWarningKey = "", materialWarningPopup = null;
        self.showContinuousPrintMaterialWarning = function (status, statusType) {
            var state = self.state();
            var blocked = state.connected && state.supported && statusType === "NEEDS_ACTION" &&
                typeof status === "string" && /^(SpoolManager:|Need .+ in tool )/i.test(status);
            var message = blocked ? "Cannot start print: " + status + ". Check the selected spool and remaining filament in SpoolManager, then retry Continuous Print." : "";
            var notice = $("#rme-material-start-warning");
            if (message && !notice.length) {
                notice = $('<div id="rme-material-start-warning" class="alert alert-warning" role="alert"></div>');
                $("#state .progress").first().before(notice);
            }
            notice.text(message).toggle(!!message);
            if (message === materialWarningKey) return;
            materialWarningKey = message;
            if (materialWarningPopup && typeof materialWarningPopup.remove === "function") materialWarningPopup.remove();
            materialWarningPopup = message ? new PNotify({title: "Print start blocked: material check", text: message,
                type: "warning", hide: false, text_escape: true}) : null;
        };
        self.installContinuousPrintMaterialWarning = function () {
            if (self.continuousPrintWarningInstalled) return;
            var native = self.printerState;
            if (!ko.isObservable(native.continuousPrintStateString) || !ko.isObservable(native.continuousPrintStateStatus)) return;
            self.continuousPrintWarningInstalled = true;
            var update = function () { self.showContinuousPrintMaterialWarning(
                native.continuousPrintStateString(), native.continuousPrintStateStatus()); };
            native.continuousPrintStateString.subscribe(update);
            native.continuousPrintStateStatus.subscribe(update);
            self.state.subscribe(update);
            update();
        };
        self.settingsStorageExpanded = ko.observable(false);
        self.settingsPrinterExpanded = ko.observable(false);
        self.settingsFirmwareExpanded = ko.observable(false);
        self.cancelObjects = ko.observableArray([]);
        self.objectPreview = ko.observable({objects: [], bed: []});
        self.objectProgress = ko.observable(null);
        self.previewFile = null;
        self.fromCurrentData = function (data) {
            var file = ((data.job || {}).file || {}).path;
            var flags = (data.state || {}).flags || {};
            var active = !!(flags.printing || flags.paused);
            var previous = self.objectProgress();
            self.objectProgress({file: file, active: active, position: (data.progress || {}).filepos});
            if (active && (!previous || !previous.active || previous.file !== file)) {
                self.previewFile = null;
                updateSelectedPreview();
            }
        };
        self.fromHistoryData = self.fromCurrentData;
        self.installDashboardHeight = function () {
            var element = document.getElementById("tab_plugin_dashboard");
            var dashboard = element && ko.dataFor(element);
            if (!dashboard || !ko.isObservable(dashboard.totalHeight) || dashboard._rmeHeightInstalled) return;
            dashboard._rmeHeightInstalled = true;
            var updating = false, previousFile = ko.unwrap(self.printerState.filepath);
            function update() {
                if (updating || !self.state().supported) return;
                updating = true;
                try {
                    var file = ko.unwrap(self.printerState.filepath);
                    if (file !== previousFile) {
                        previousFile = file;
                        dashboard.totalHeight("-");
                    }
                    var limit = Number((self.state().machine || {}).z_max);
                    if (!isFinite(limit) || limit <= 0) limit = 10000;
                    function valid(value) {
                        return value !== null && value !== undefined && value !== "" &&
                            isFinite(Number(value)) && Number(value) > 0 && Number(value) <= limit;
                    }
                    var preview = self.objectPreview();
                    var height = file && preview.file === file && valid(preview.height) ?
                        Number(preview.height) : Number(dashboard.totalHeight());
                    dashboard.totalHeight(valid(height) ? height.toFixed(2) : "-");
                    var current = Number(ko.unwrap(dashboard.currentHeight));
                    var percent = valid(height) && isFinite(current) ? Math.max(0, Math.min(100, current / height * 100)) : 0;
                    if (ko.isObservable(dashboard.heightProgressString)) dashboard.heightProgressString(percent);
                    if (ko.isObservable(dashboard.heightProgressBarString)) dashboard.heightProgressBarString(valid(height) ? Math.round(percent) + "%" : "—");
                } finally { updating = false; }
            }
            [dashboard.totalHeight, dashboard.currentHeight, self.objectPreview, self.state, self.printerState.filepath].forEach(function (value) {
                if (ko.isObservable(value)) value.subscribe(update);
            });
            update();
        };
        function updateSelectedPreview() {
            var path = ko.unwrap(self.printerState.filepath);
            if (path !== self.previewFile) {
                self.previewFile = path;
                self.objectPreview({objects: [], bed: []});
                if (path) $.getJSON(BASEURL + "plugin/rme_compatibility/object-preview").done(function (data) {
                    if (self.previewFile === path && data.file === path) self.objectPreview(data);
                });
            }
        }
        self.objectBedBox = ko.pureComputed(function () {
            var bed = self.objectPreview().bed || [];
            if (bed.length < 3) return "0 0 250 250";
            var xs = bed.map(function (p) { return p[0]; }), ys = bed.map(function (p) { return p[1]; });
            return [Math.min(...xs), -Math.max(...ys), Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)].join(" ");
        });
        self.objectBedPoints = ko.pureComputed(function () {
            return (self.objectPreview().bed || []).map(function (p) { return p[0] + "," + (-p[1]); }).join(" ");
        });
        self.objectStatus = ko.observable("Refresh to load the current object list.");
        self.refreshObjects = function () {
            self.objectPreview({objects: [], bed: []});
            $.getJSON(BASEURL + "plugin/rme_compatibility/object-preview").done(function (data) {
                self.objectPreview(data);
                self.objectStatus("First-layer extrusion paths. " + (data.warnings || []).join(" "));
            }).fail(function (xhr) { self.objectStatus(responseError(xhr)); });
            OctoPrint.simpleApiCommand("cancelobject", "objlist", {})
                .fail(function (xhr) { self.objectStatus(responseError(xhr)); });
        };
        self.cancelOverviewObject = function (obj, alreadyConfirmed) {
            if (obj.id === undefined || obj.id === null) {
                self.objectStatus("No unique Cancel Object mapping for this shape. Refresh the object list first.");
                return;
            }
            if (obj.cancelled) return;
            if (!obj.cancellable) { self.objectStatus(obj.reason || "This object cannot be cancelled safely."); return; }
            if (alreadyConfirmed !== true && !window.confirm("Cancel object " + obj.object + "?")) return;
            var file = self.objectPreview().file;
            var jobId = self.objectPreview().job_id;
            $.getJSON(BASEURL + "plugin/rme_compatibility/object-preview").done(function (data) {
                if (!file || !jobId || data.file !== file || data.job_id !== jobId) { self.refreshObjects(); return; }
                var rows = (data.objects || []).filter(function (row) { return row.name === obj.object; });
                if (rows.length !== 1 || !rows[0].cancellable) {
                    self.objectStatus(rows.length === 1 ? rows[0].reason : "Object labels are unavailable.");
                    return;
                }
                self.command("cancel_object", {id: obj.id, file: file, job_id: jobId})
                .done(self.refreshObjects)
                .fail(function (xhr) { self.objectStatus(responseError(xhr)); });
            }).fail(function (xhr) { self.objectStatus(responseError(xhr)); });
        };
        function objectSafety(object, metadata) {
            var preview = self.objectPreview(), progress = self.objectProgress();
            var active = progress ? progress.active && progress.file === preview.file : preview.active;
            var position = progress && progress.file === preview.file ? progress.position : preview.filepos;
            var end = metadata && metadata.last_print_end;
            var completed = typeof position === "number" && typeof end === "number" && position >= end;
            var reason = !metadata || typeof end !== "number" ? "No unambiguous object labels were found" : metadata.safety_reason;
            if (!active || !preview.job_id) reason = "No matching local print is active";
            else if (completed) reason = "This object has finished being queued for printing";
            else if (typeof position !== "number") reason = "Current print position is unavailable";
            if (object.id === undefined || object.id === null) reason = "No unique Cancel Object mapping";
            return Object.assign({}, object, {completed: completed, cancellable: !reason && !object.cancelled, reason: reason});
        }
        self.objectList = ko.pureComputed(function () {
            return self.cancelObjects().map(function (object) {
                var matches = (self.objectPreview().objects || []).filter(function (row) { return row.name === object.object; });
                return objectSafety(object, matches.length === 1 ? matches[0] : null);
            });
        });
        self.objectMap = ko.pureComputed(function () {
            return (self.objectPreview().objects || []).map(function (o) {
                var matches = self.cancelObjects().filter(function (c) { return c.object === o.name; });
                var match = matches.length === 1 ? matches[0] : {};
                return objectSafety({object: o.name, id: match.id, cancelled: !!match.cancelled,
                    path: o.segments.map(function (s) {
                        return "M" + s[0] + " " + (-s[1]) + "L" + s[2] + " " + (-s[3]);
                    }).join(" ")}, o);
            });
        });
        self.syncNativeObjectButtons = function () {
            if (!self.state().supported) return;
            $("#tab_plugin_cancelobject .cancel-btn").each(function () {
                var button = this;
                var rows = self.objectList().filter(function (row) { return String(row.id) === String(button.value); });
                var row = rows.length === 1 ? rows[0] : null;
                button.disabled = !row || !row.cancellable;
                button.title = row ? (row.reason || "Cancel object") : "Object boundaries are unavailable";
                if (row) button.textContent = row.cancelled ? "Cancelled" : row.completed ? "Finished" : "Cancel";
            });
        };
        self.objectList.subscribe(function () { self.syncNativeObjectButtons(); });
        self.state = ko.observable({
            connected: false,
            supported: false,
            session: {},
            machine: {},
            active_tool: {},
            loaded_filaments: [],
            stats: {},
            storage: {},
            firmware: {},
            spoolmanager: {},
            firmware_files: []
        });
        // Constructors run before any view model is bound. Patch the shared
        // row template here, not in onBeforeBinding (temperature binds first).
        var temperatureTemplate = $("#temprow-template");
        if (temperatureTemplate.length && parameters[4]) {
            parameters[4].rmeSendTemperature = function (command) { return OctoPrint.printer.commands(command); };
            // jQuery.html() parses table-cell fragments and can insert element
            // children into this script. Knockout reads script.text, which then
            // contains only whitespace: every heater row becomes empty.
            temperatureTemplate[0].textContent = RmePassiveTools.install(parameters[4], self.state, ko.unwrap,
                temperatureTemplate[0].textContent, formatTemperature,
                function () { return OctoPrintClient.createRejectedDeferred(); });
            RmePassiveTools.installRows(document);
            var profileUpdated = parameters[4]._printerProfileUpdated;
            parameters[4]._printerProfileUpdated = function () {
                var result = profileUpdated.apply(this, arguments);
                if (RmePassiveTools.isIndx(self.state()) || self.tune().chamber_heater === 1) parameters[4].hasChamber(true);
                return result;
            };
            var plotPresentationKey = null;
            self.state.subscribe(function (state) {
                var indx = RmePassiveTools.isIndx(state);
                if (indx || (state.tune || {}).chamber_heater === 1) parameters[4].hasChamber(true);
                var key = indx ? "indx:" + String((state.active_tool || {}).physical) : "native";
                if (key === plotPresentationKey) return;
                plotPresentationKey = key;
                // OctoPrint already plots incoming temperature samples. Only
                // redraw here when RME changes which physical head is shown;
                // inventory, progress and settings snapshots are not samples.
                parameters[4].updatePlot();
            });
        }
        self.transportRecoveryRequired = ko.pureComputed(function () {
            return !!((self.state().firmware || {}).recovery_required);
        });
        self.tick = ko.observable(Date.now());
        self.corePrintClock = null;
        self.pendingUpload = ko.observable(null);
        self.piUploadActive = ko.observable(false);
        self.piUploadProgress = ko.observable(0);
        self.pendingStorageUpload = ko.observable(null);
        self.storageUploadActive = ko.observable(false);
        self.storageUploadProgress = ko.observable(0);
        self.downloadChoiceEntry = ko.observable(null);
        self.handledDownloadJobs = {};
        self.activeDownloadJobId = null;
        // Deliberately not persisted: reopening OctoPrint must not replay a
        // previous automatic save, even for the same authenticated user.
        self.downloadClientId = window.crypto && typeof window.crypto.randomUUID === "function" ?
            window.crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
        self.nativeFilesKey = "";
        self.fileManagerBridgeInstalled = false;
        self.allViewModelsBound = false;
        self.spoolManagerPanelInstalled = false;
        self.octoprintFirmwareEntry = ko.observable(null);
        self.selectedFirmware = ko.observable();
        self.partialCleanupPath = ko.observable("");
        self.mappingRows = ko.observableArray([]);
        self.mappingExpanded = ko.observable(true);
        self.fallbackSelections = ko.observable({});
        self.fallbacksFor = function (row) { return self.fallbackSelections()[row.logical] || []; };
        self.fallbackChoices = function (row) {
            var occupied = self.graphicalMappingRows().map(function (r) { return self.mappingEnabled() ? Number(r.physical()) : r.logical; });
            Object.keys(self.fallbackSelections()).forEach(function (key) { occupied = occupied.concat(self.fallbackSelections()[key]); });
            var color = self.mappingRequirement(row).color;
            function distance(other) {
                if (!/^#[0-9a-f]{6}$/i.test(color || "") || !/^#[0-9a-f]{6}$/i.test(other || "")) return 200000;
                return [1, 3, 5].reduce(function (sum, i) { return sum + Math.pow(parseInt(color.substr(i, 2), 16) - parseInt(other.substr(i, 2), 16), 2); }, 0);
            }
            return self.mappingChoices(row).filter(function (c) { return c.compatible && occupied.indexOf(c.tool) < 0; })
                .sort(function (a, b) { return distance(a.color) - distance(b.color) || a.tool - b.tool; });
        };
        self.appendFallback = function (row, tool) {
            var next = Object.assign({}, self.fallbackSelections());
            next[row.logical] = self.fallbacksFor(row).concat([Number(tool)]);
            self.fallbackSelections(next);
            self.touchToolmap();
        };
        self.removeFallback = function (row, tool) {
            var next = Object.assign({}, self.fallbackSelections());
            next[row.logical] = self.fallbacksFor(row).filter(function (value) { return value !== tool; });
            self.fallbackSelections(next);
        };
        self.mappingRequirement = function (row) {
            return ((self.prompt().requirements || []).filter(function (item) {
                return Number(item.logical) === row.logical;
            })[0] || {});
        };
        self.graphicalMappingRows = ko.pureComputed(function () {
            return self.mappingRows().filter(function (row) { return !!self.mappingRequirement(row).material; });
        });
        self.mappingColor = function (value) { return /^#[0-9a-f]{6}$/i.test(value || "") ? value : "#808080"; };
        self.mappingChoices = function (row) {
            var required = mappingMaterial(self.mappingRequirement(row).material);
            return self.physicalTools().map(function (tool) {
                var loaded = (self.state().loaded_filaments || []).filter(function (item) { return Number(item.tool) === tool; })[0] || {};
                return {tool: tool, color: self.mappingColor(loaded.color), label: self.mappingToolLabel(tool),
                    suggested: Number((self.prompt().recommendation || {})[row.logical]) === tool,
                    compatible: !!required && required === mappingLoadedMaterial(loaded)};
            });
        };
        self.chooseMappingTool = function (row, choice) {
            if (!choice.compatible) return;
            self.touchToolmap();
            var previous = row.physical();
            self.mappingRows().forEach(function (other) {
                if (other !== row && Number(other.physical()) === choice.tool) other.physical(previous);
            });
            row.physical(choice.tool);
            self.fallbackSelections({});
            self.mappingEnabled(true);
        };
        self.useRecommendedMapping = function () {
            var recommendation = self.prompt().recommendation;
            if (!recommendation) return;
            self.touchToolmap();
            self.mappingRows().forEach(function (row) { row.physical(Number(recommendation[row.logical])); });
            self.fallbackSelections({});
            self.mappingEnabled(true);
        };
        self.materialMappingValid = ko.pureComputed(function () {
            return self.graphicalMappingRows().length > 0 && self.graphicalMappingRows().every(function (row) {
                var tool = self.mappingEnabled() ? Number(row.physical()) : row.logical;
                return self.mappingChoices(row).some(function (choice) { return choice.tool === tool && choice.compatible; });
            });
        });
        self.toolmapApprovalProblem = ko.pureComputed(function () {
            var prompt = self.prompt();
            if (prompt.kind !== "toolmap") return "No print tool review is pending.";
            if (prompt.review_id && prompt.native_state !== "editing") {
                return prompt.message || "Waiting for the printer tool review to open.";
            }
            if (!self.graphicalMappingRows().length) return "Slicer material metadata is unavailable; no material mapping can be verified.";
            var invalid = self.graphicalMappingRows().filter(function (row) {
                var tool = self.mappingEnabled() ? Number(row.physical()) : row.logical;
                return !self.mappingChoices(row).some(function (choice) { return choice.tool === tool && choice.compatible; });
            });
            return invalid.length ? "Choose a matching loaded material for slicer T" + invalid[0].logical +
                " (" + self.mappingRequirement(invalid[0]).material + ")." : "";
        });
        self.canApplyToolmap = ko.pureComputed(function () { return !self.toolmapApprovalProblem(); });
        self.spooljoinFrom = ko.observable(0);
        self.spooljoinTo = ko.observable(1);
        self.spooljoin = ko.pureComputed(function () { return self.state().spooljoin || {}; });
        self.querySpooljoin = function () { self.command("query_spooljoin"); };
        self.addSpooljoin = function () {
            self.command("add_spooljoin", {from: self.spooljoinFrom(), to: self.spooljoinTo()});
        };
        self.resetSpooljoin = function () {
            if (window.confirm("Clear all SpoolJoin chains for this print session?")) self.command("reset_spooljoin");
        };
        self.mappingToolLabel = function (tool) {
            var rows = self.state().loaded_filaments || [];
            var loaded = rows.filter(function (row) { return Number(row.tool) === Number(tool); })[0] || {};
            return "T" + tool + " · " + self.loadedFilamentLabel(loaded) +
                (loaded.color_name ? " · " + loaded.color_name : "");
        };
        self.mappingEnabled = ko.observable(true);
        self.physicalTools = ko.observableArray([]);
        self.spoolSelectionRows = ko.observableArray([]);
        self.newSpoolTool = ko.observable(0);
        self.unlockPin = ko.observable("");
        self.lightScreen = ko.observable(100);
        self.tuneSpeed = ko.observable(100);
        self.tuneFan = ko.observable(0);
        self.bucketSummary = ko.pureComputed(function () {
            var t = self.tune();
            if (!(t.bucket_capacity > 0) || !(t.bucket_threshold > 0) || !(t.bucket_tenths >= 0)) return "";
            return "Purge bucket: " + (t.bucket_tenths / 10).toFixed(1) + " / " + t.bucket_capacity +
                " pellet equivalents. Pause threshold: " + t.bucket_threshold + ".";
        });
        self.heaterStatus = ko.pureComputed(function () {
            var t = self.tune();
            if (t.heater_fault) return "Active Heater fault. Check the printer before continuing.";
            if (t.heater_held) return "Active Heater on hold. Check the printer.";
            if (t.chamber_heater !== 1) return "";
            return "Active Heater detected" + (t.chamber_limit > 0 ? " · chamber limit " + t.chamber_limit + " °C" : "");
        });
        self.xlFanRows = [
            {kind: "enclosure_min_pwm", label: "Enclosure fan minimum", draft: ko.observable("")},
            {kind: "heater_fan_pwm", label: "Active Heater fans", draft: ko.observable("")}
        ];
        self.xlFanValue = function (row) {
            var raw = self.tune()[row.kind];
            return raw === -1 ? "Auto" : raw >= 0 && raw <= 255 ? Math.round(raw * 100 / 255) + "%" : "";
        };
        self.xlFanManualEnabled = function (row) {
            var t = self.tune();
            return self.tuneEnabled() && (row.kind !== "heater_fan_pwm" || (t.chamber_heater === 1 && !t.heater_held && !t.heater_fault));
        };
        self.setXlFan = function (row) {
            if (self.xlFanManualEnabled(row) && /^\d{1,3}$/.test(row.draft()) && Number(row.draft()) <= 100)
                self.command("set_print_override", {kind: row.kind, value: Number(row.draft())});
        };
        self.resetXlFan = function (row) {
            self.command("set_print_override", {kind: row.kind, value: "auto"});
        };
        self.tuneFlows = ko.observableArray([]);
        self.dashboardWidgetOptions = [
            {key: "dashboard_rme_progress", title: "RME workflow progress circle", initial: true},
            {key: "dashboard_rme_bar", title: "RME workflow overlay on OctoPrint progress bar", initial: true},
            {key: "dashboard_tool_changes", title: "RME planned tool changes completed", initial: true},
            {key: "dashboard_dock_fan", title: "RME dock fan speed", label: "Dock fan", field: "dock_fan", rpm: "dock_rpm", type: "pwm"},
            {key: "dashboard_heatbreak_fan", title: "RME heatbreak fan speed", label: "Heatbreak fan", field: "heatbreak_pwm", rpm: "heatbreak_rpm", type: "pwm"},
            {key: "dashboard_part_fan_rpm", title: "RME measured part-cooling fan RPM", label: "Part fan RPM", field: "part_fan_rpm", type: "rpm", max: 15000},
            {key: "dashboard_controller_fan", title: "RME controller cooling fan speed", label: "Controller fan", field: "controller_fan_pwm", rpm: "controller_fan_rpm", type: "pwm"},
            {key: "dashboard_heatbreak_temp", title: "RME heatbreak temperature", label: "Heatbreak temp", field: "heatbreak_temp", type: "temp", max: 120},
            {key: "dashboard_buddy_mcu", title: "RME Buddy MCU temperature", label: "Buddy MCU", field: "buddy_mcu", type: "temp", max: 150},
            {key: "dashboard_buddy_board", title: "RME Buddy board temperature", label: "Buddy board", field: "buddy_board", type: "temp", max: 150},
            {key: "dashboard_head_mcu", title: "RME toolhead MCU temperature", label: "Head MCU", field: "head_mcu", type: "temp", max: 150},
            {key: "dashboard_head_board", title: "RME toolhead board temperature", label: "Head board", field: "head_board", type: "temp", max: 150},
            {key: "dashboard_head_ambient", title: "RME INDX head ambient temperature", label: "Head ambient", field: "head_ambient", type: "temp", max: 100},
            {key: "dashboard_chamber_temp", title: "RME chamber temperature", label: "Chamber", field: "chamber_temp", type: "temp", max: 100}
        ];
        var dashboardFallbackSettings = {}, dashboardSubscriptions = [];
        self.dashboardWidgetSetting = function (option) {
            var settings = (((self.settings || {}).settings || {}).plugins || {}).rme_compatibility || dashboardFallbackSettings;
            if (!ko.isObservable(settings[option.key])) {
                settings[option.key] = ko.observable(settings[option.key] === undefined ? !!option.initial : !!settings[option.key]);
            }
            return settings[option.key];
        };
        self.dashboardWidgetEnabled = function (key) {
            var option = self.dashboardWidgetOptions.filter(function (item) { return item.key === key; })[0];
            return option ? !!ko.unwrap(self.dashboardWidgetSetting(option)) : false;
        };
        self.installDashboardWidgets = function () {
            var element = document.getElementById("tab_plugin_dashboard");
            var dashboard = element && ko.dataFor(element);
            self.dashboardWidgetOptions.forEach(function (option) {
                var enabled = self.dashboardWidgetSetting(option);
                if (dashboardSubscriptions.indexOf(enabled) < 0) {
                    dashboardSubscriptions.push(enabled);
                    enabled.subscribe(function () {
                        self.renderToolChangeWidget(); self.renderDashboardSensors(); scheduleCoreWorkflowRender();
                    });
                }
                if (!dashboard || !ko.isObservable(dashboard.widgetsSettings)) return;
                var row = dashboard.widgetsSettings().filter(function (item) { return item.rmeKey === option.key; })[0];
                if (row) row.enabled = enabled;
                else dashboard.widgetsSettings.push({title: option.title, enabled: enabled, rmeKey: option.key});
            });
        };
        self.onSettingsBeforeShow = function () { self.installDashboardWidgets(); };
        // Use Dashboard's existing gauge grid, including when its fan is hidden.
        // Never append a gauge to the tab/progress wrapper or freeze its CSS size.
        function dashboardGaugeGrid(root, fan) {
            var grid = fan.closest(".dashboardGridContainer");
            if (!grid.length) grid = root.find(".dashboard_threeQuarterGauge").not(".rme-dashboard-gauge").first().closest(".dashboardGridContainer");
            if (!grid.length) grid = root.find(".rme-dashboard-gauge-grid").first();
            if (!grid.length) grid = root.find(".dashboardGridContainer").first();
            return grid;
        }
        function refreshDashboardGrid(root) {
            root.find(".dashboardGridContainer").each(function () {
                var grid = $(this);
                grid.toggleClass("rme-dashboard-gauge-grid", grid.children(".rme-dashboard-gauge").length > 0);
            });
        }
        function fitDashboardValue(element, text, size) {
            // Dashboard's global SVG text rules override presentation attributes.
            element.text(text).css("font-size", size + "px");
            var width = text.length * size * 0.65;
            element.attr({textLength: width > 78 ? 78 : null,
                lengthAdjust: width > 78 ? "spacingAndGlyphs" : null});
        }
        self.dashboardSensorReadings = ko.pureComputed(function () {
            var tune = self.state().tune || {}, age = self.tick() - Number(tune.updated || 0) * 1000;
            var fresh = !!self.state().connected && !!self.state().supported && age >= -5000 && age < 15000;
            var nativeSettings = (((self.settings || {}).settings || {}).plugins || {}).dashboard || {};
            var fahrenheit = ko.unwrap(nativeSettings.useFahrenheit) === true;
            return self.dashboardWidgetOptions.filter(function (option) {
                return option.field && self.dashboardWidgetEnabled(option.key);
            }).map(function (option) {
                var raw = tune[option.field], rpm = tune[option.rpm];
                var known = fresh && typeof raw === "number" && isFinite(raw) &&
                    (option.type === "temp" ? raw !== -1 && raw > -100 && raw < 500 : raw >= 0 && raw <= (option.type === "pwm" ? 255 : 100000));
                var measured = fresh && typeof rpm === "number" && isFinite(rpm) && rpm >= 0 && rpm <= 100000;
                var value = known ? (option.type === "pwm" ? Math.round(raw * 100 / 255) :
                    option.type === "temp" ? Math.round((fahrenheit ? raw * 9 / 5 + 32 : raw) * 10) / 10 : Math.round(raw)) : null;
                return {key: option.key, title: option.title, label: option.label,
                    text: known ? value + (option.type === "temp" ? (fahrenheit ? "°F" : "°C") : option.type === "pwm" ? "%" : "") : "—",
                    detail: !fresh ? "Waiting for telemetry" : !known ? "Unavailable" : option.rpm ?
                        (measured ? Math.round(rpm) + " RPM" : "RPM unavailable") : option.type === "rpm" ? "Measured RPM" : "Measured temperature",
                    fraction: known ? Math.max(0, Math.min(1, raw / (option.type === "pwm" ? 255 : option.max))) : 0,
                    description: option.type === "pwm" ? "Commanded PWM percentage; RPM is a separate measurement." :
                        "Read-only sensor. Gauge range is a display scale, not a safety threshold."};
            });
        });
        self.renderDashboardSensors = function () {
            var root = $("#tab_plugin_dashboard");
            if (!root.length) return;
            // Dashboard's native fan updates ignore a zero value and can also
            // miss firmware-internal M976 fan changes. Prefer fresh firmware
            // PWM readback, not the last host M106 or a flow multiplier (F0).
            var tune = self.state().tune || {}, age = self.tick() - Number(tune.updated || 0) * 1000;
            var dashboard = ko.dataFor(root[0]);
            if (self.state().supported && self.state().connected && age >= -5000 && age < 15000 &&
                typeof tune.fan === "number" && isFinite(tune.fan) && tune.fan >= 0 && tune.fan <= 255 &&
                dashboard && ko.isWriteableObservable(dashboard.fanSpeed)) {
                var formatterChanged = false;
                // Dashboard formats zero as Off, but its offset formatter's
                // truthiness check draws a 99%-full ring for that same zero.
                // Keep native/custom nonzero behavior and live gauge geometry.
                if (typeof dashboard.formatFanOffset === "function" && !dashboard.formatFanOffset.rmeZeroOffsetFix) {
                    var originalFanOffset = dashboard.formatFanOffset;
                    var fixedFanOffset = function (speed) {
                        if (speed === 0) {
                            var length = Number(ko.unwrap(dashboard.tempGaugePathLen));
                            if (isFinite(length) && length > 0) return length.toFixed(2);
                        }
                        return originalFanOffset.apply(this, arguments);
                    };
                    fixedFanOffset.rmeZeroOffsetFix = true;
                    dashboard.formatFanOffset = fixedFanOffset;
                    formatterChanged = true;
                }
                var fanPercent = Math.round(tune.fan * 100 / 255);
                var sameFanPercent = dashboard.fanSpeed() === fanPercent;
                dashboard.fanSpeed(fanPercent);
                // Installing a formatter is not itself an observable change.
                if (formatterChanged && sameFanPercent && typeof dashboard.fanSpeed.valueHasMutated === "function") {
                    dashboard.fanSpeed.valueHasMutated();
                }
            }
            if (!self.state().supported || !self.state().connected) {
                root.find(".rme-dashboard-sensor").remove();
                refreshDashboardGrid(root); return;
            }
            var readings = self.dashboardSensorReadings(), ids = readings.map(function (reading) { return "rme-" + reading.key; });
            root.find(".rme-dashboard-sensor").each(function () { if (ids.indexOf(this.id) < 0) $(this).remove(); });
            var fan = root.find(".dashboard_threeQuarterGauge").filter(function () {
                return String($(this).attr("data-bind") || "").indexOf("'fan'") >= 0;
            }).first();
            var nativeSvg = fan.children("svg").first(), nativeArc = nativeSvg.find("path.dashboardGauge").first();
            var arc = nativeArc.attr("d") || "M31.82 108.18a54 54 0 1 1 76.36 0";
            var length = parseFloat(nativeArc.attr("stroke-dasharray")) || 254.47;
            var area = dashboardGaugeGrid(root, fan);
            if (!area.length) return;
            readings.forEach(function (reading) {
                var widget = root.find("#rme-" + reading.key);
                if (!widget.length) {
                    widget = $('<div class="dashboardGridItem dashboard_threeQuarterGauge rme-dashboard-gauge rme-dashboard-sensor" role="status">' +
                        '<svg width="140" height="140" viewBox="0 0 140 140" role="img"><path class="bg" stroke="#ccc" fill="none" />' +
                        '<path class="dashboardGauge rme-sensor-gauge" stroke="#09c" fill="none" />' +
                        '<text class="rme-sensor-value" font-size="23" x="50%" y="48%" dominant-baseline="middle" text-anchor="middle" fill="#08c"></text>' +
                        '</svg><div class="rme-gauge-label rme-sensor-caption"></div>' +
                        '<div class="rme-gauge-detail rme-sensor-detail"></div></div>')
                        .attr("id", "rme-" + reading.key).appendTo(area);
                }
                widget.children("svg").attr({viewBox: nativeSvg.attr("viewBox") || "0 0 140 140", "aria-label": reading.title});
                if (widget.parent()[0] !== area[0]) widget.appendTo(area);
                widget.find("path").attr("d", arc);
                widget.find(".rme-sensor-gauge").attr({"stroke-dasharray": length, "stroke-dashoffset": length * (1 - reading.fraction)});
                fitDashboardValue(widget.find(".rme-sensor-value"), reading.text, 23);
                widget.find(".rme-sensor-detail").text(reading.detail);
                widget.find(".rme-sensor-caption").text(reading.label);
                widget.attr({"aria-label": reading.title + ": " + reading.text + ", " + reading.detail,
                    title: reading.title + ": " + reading.text + ", " + reading.detail + ". " + reading.description});
            });
            refreshDashboardGrid(root);
        };
        self.dashboardSensorReadings.subscribe(function () { self.renderDashboardSensors(); });
        self.toolChangeGauge = ko.pureComputed(function () {
            var stats = self.state().tool_changes || {};
            var progress = self.objectProgress();
            var active = !!self.state().connected && !!stats.active && !(progress && (!progress.active || progress.file !== stats.file));
            var known = active && Number.isInteger(stats.remaining) && Number.isInteger(stats.total) &&
                stats.remaining >= 0 && stats.total >= stats.remaining;
            return {active: active, known: known, text: !active ? "No active local print" :
                known ? (stats.total - stats.remaining) + "/" + stats.total : "Calculating…",
                fraction: known ? (stats.total === 0 ? 1 : (stats.total - stats.remaining) / stats.total) : 0};
        });
        self.toolChangeText = ko.pureComputed(function () { return self.toolChangeGauge().text; });
        self.renderToolChangeWidget = function () {
            var root = $("#tab_plugin_dashboard");
            if (!root.length) return;
            var widget = root.find("#rme-tool-changes-dashboard");
            if (!self.state().supported || !self.state().connected || !self.dashboardWidgetEnabled("dashboard_tool_changes")) {
                widget.remove(); refreshDashboardGrid(root); return;
            }
            if (!widget.length) {
                widget = $('<div id="rme-tool-changes-dashboard" class="dashboardGridItem dashboard_threeQuarterGauge rme-dashboard-gauge" role="status" aria-live="polite">' +
                    '<svg width="140" height="140" viewBox="0 0 140 140" role="img" aria-label="Planned tool changes completed">' +
                    '<path class="bg rme-tool-changes-track" stroke="#ccc" fill="none" />' +
                    '<path class="dashboardGauge rme-tool-changes-gauge" stroke="#09c" fill="none" />' +
                    '<text class="dashboardGauge rme-tool-changes-value" font-size="24" x="50%" y="48%" dominant-baseline="middle" text-anchor="middle" fill="#08c"></text>' +
                    '</svg><div class="rme-gauge-label rme-tool-changes-caption">Tool changes</div>' +
                    '<div class="rme-gauge-detail">completed</div></div>');
            }
            var fan = root.find(".dashboard_threeQuarterGauge").filter(function () {
                return String($(this).attr("data-bind") || "").indexOf("'fan'") >= 0;
            }).first();
            var area = dashboardGaugeGrid(root, fan);
            if (!area.length) { widget.remove(); return; }
            var anchor = root.find("#rme-dashboard-progress");
            if (!anchor.length) anchor = fan;
            if (anchor.length && widget.prev()[0] !== anchor[0]) widget.insertAfter(anchor);
            if (widget.parent()[0] !== area[0]) widget.appendTo(area);
            var svg = fan.children("svg").first(), gauge = svg.find("path.dashboardGauge").first();
            var arc = gauge.attr("d") || "M31.82 108.18a54 54 0 1 1 76.36 0";
            var length = parseFloat(gauge.attr("stroke-dasharray")) || 254.47;
            widget.children("svg").attr("viewBox", svg.attr("viewBox") || "0 0 140 140");
            var value = self.toolChangeGauge();
            widget.find("path").attr("d", arc);
            widget.find(".rme-tool-changes-gauge").attr({"stroke-dasharray": length, "stroke-dashoffset": length * (1 - value.fraction)});
            fitDashboardValue(widget.find(".rme-tool-changes-value"), value.known ? value.text : "—",
                value.text.length > 11 ? 14 : value.text.length > 7 ? 18 : 24);
            widget.attr("aria-label", "Planned tool changes completed: " + value.text)
                .attr("title", value.text + " planned tool changes completed. Initial pickup excluded; based on queued G-code, not percentage.");
            refreshDashboardGrid(root);
        };
        self.toolChangeGauge.subscribe(function () { self.renderToolChangeWidget(); });
        self.tune = ko.pureComputed(function () { return self.state().tune || {}; });
        self.tuneAvailable = ko.pureComputed(function () {
            return !!self.state().connected && Number((self.state().machine || {}).tune) === 1;
        });
        self.tuneFanPercent = ko.pureComputed(function () {
            var raw = self.tune().fan;
            return raw !== undefined && Number(raw) >= 0 && Number(raw) <= 255 ? Math.round(Number(raw) * 100 / 255) : null;
        });
        self.tuneDockFanPercent = ko.pureComputed(function () {
            var raw = self.tune().dock_fan;
            return raw !== undefined && Number(raw) >= 0 && Number(raw) <= 255 ? Math.round(Number(raw) * 100 / 255) : null;
        });
        self.tuneEnabled = ko.pureComputed(function () {
            var updated = Number(self.tune().updated || 0) * 1000;
            return self.tuneAvailable() && self.tick() - updated < 15000 &&
                !self.transportRecoveryRequired() && !self.navbarTransferActive() &&
                !(self.state().lock || {}).locked;
        });
        self.pendingLight = ko.observable(null);
        self.tuneLight = ko.pureComputed(function () {
            var pending = self.pendingLight();
            var value = self.tune().light === undefined ? -1 : Number(self.tune().light);
            if (pending && self.state().connected && self.tick() < pending.until) value = pending.value;
            return self.chamberLightPrinterBusy() && value > 0 ? 1 : value;
        });
        self.tune.subscribe(function (snapshot) {
            var pending = self.pendingLight();
            if (pending && Number(snapshot.light) === pending.value && Number(snapshot.updated) > pending.sent) self.pendingLight(null);
        });
        self.requestChamberLight = function (value) {
            if (!self.tuneLightingEnabled()) return;
            value = self.chamberLightPrinterBusy() ? (value > 0 ? 1 : 0) : value;
            var pending = {value: value, sent: Date.now() / 1000, until: Date.now() + 5000};
            self.pendingLight(pending);
            var request = self.command("set_print_override", {kind: "light", value: value});
            if (request && request.fail) request.fail(function () {
                if (self.pendingLight() === pending) self.pendingLight(null);
            });
        };
        self.tuneLightingEnabled = ko.pureComputed(function () {
            // Long print commands can delay snapshots. Lighting remains safe
            // to request without disabling it merely because telemetry is old.
            return self.tuneAvailable() && self.tuneLight() >= 0 &&
                !self.transportRecoveryRequired() && !self.navbarTransferActive() &&
                !(self.state().lock || {}).locked;
        });
        self.pendingLcd = ko.observable(null);
        self.tuneLcd = ko.pureComputed(function () {
            var pending = self.pendingLcd();
            if (pending && self.state().connected && self.tick() < pending.until) return pending.value;
            return self.tune().lcd === undefined ? -1 : Number(self.tune().lcd);
        });
        self.tune.subscribe(function (snapshot) {
            var pending = self.pendingLcd();
            if (pending && Number(snapshot.lcd) === pending.value && Number(snapshot.updated) > pending.sent) self.pendingLcd(null);
        });
        self.changeTuneLcd = function (_, event) {
            if (!self.tuneLightingEnabled()) return;
            var pending = {value: Number(event.target.value), sent: Date.now() / 1000, until: Date.now() + 5000};
            self.pendingLcd(pending);
            var request = self.command("set_print_override", {kind: "lcd", value: pending.value});
            if (request && request.fail) request.fail(function () {
                if (self.pendingLcd() === pending) self.pendingLcd(null);
            });
            event.target.value = self.tuneLcd();
        };
        self.printBrightnessRows = [
            {kind: "screen", label: "LCD", draft: ko.observable(100)},
            {kind: "chamber", label: "Chamber", draft: ko.observable(100)},
            {kind: "status", label: "Status LEDs", draft: ko.observable(100)}
        ];
        self.applyPrintBrightness = function (row) {
            self.command("set_print_override", {kind: row.kind, value: Number(row.draft())});
        };
        self.applyTuneSpeed = function () { self.command("set_print_override", {kind: "speed", value: Number(self.tuneSpeed())}); };
        self.applyTuneFan = function () { self.command("set_print_override", {kind: "fan", value: Number(self.tuneFan())}); };
        self.tuneDockFan = ko.observable(0);
        self.applyTuneDockFan = function () { self.command("set_print_override", {kind: "dock_fan", value: Number(self.tuneDockFan())}); };
        self.applyTuneFlow = function (row) { self.command("set_print_override", {kind: "flow", tool: row.tool, value: Number(row.draft())}); };
        self.toggleTuneStealth = function () { self.command("set_print_override", {kind: "stealth", value: Number(self.tune().stealth) ? 0 : 1}); };
        self.changeAutoPa = function (_, event) {
            self.command("set_print_override", {kind: "auto_pa", value: Number(event.target.value)});
            event.target.value = self.tune().auto_pa;
        };
        self.changePelletEjection = function (_, event) {
            self.command("set_print_override", {kind: "pellet_ejection_entry_only", value: Number(event.target.value)});
            event.target.value = self.tune().pellet_ejection_entry_only;
        };
        self.changeChamberSetting = function (_, event) {
            var kind = event.target.getAttribute("data-chamber-setting");
            self.command("set_print_override", {kind: kind, value: Number(event.target.value)});
            event.target.value = self.tune()[kind];
        };
        self.changeTuneLight = function (_, event) {
            self.requestChamberLight(Number(event.target.value));
        };
        self.liveMapping = ko.pureComputed(function () {
            var map = self.state().toolmap || {}, mapping = map.mapping || {};
            return Object.keys(mapping).slice(0, 8).map(function (logical) {
                var physical = map.enabled ? Number(mapping[logical]) : Number(logical);
                return "T" + logical + " → " + (physical >= 0 ? "Tool " + (physical + 1) : "Unmapped");
            }).join(" · ");
        });
        self.lightChamber = ko.observable(100);
        self.lightStatus = ko.observable(100);
        self.lockPinConfig = ko.observable("");
        self.lockTimeout = ko.observable(300);
        self.lockSerial = ko.observable(true);
        self.lockEnabled = ko.observable(false);
        self.themeKeys = [
            {key: "primary", label: "primary", value: ko.observable("#3366cc")},
            {key: "progress", label: "progress", value: ko.observable("#00aa55")},
            {key: "warning", label: "warning", value: ko.observable("#ffaa00")},
            {key: "error", label: "error", value: ko.observable("#dd2222")},
            {key: "image", label: "image", value: ko.observable("#101018")}
        ];
        self.themePresets = [
            {name: "RME Indigo", colors: {primary: "#4b2e83", progress: "#4b2e83", warning: "#ffcc00", error: "#ff2f2f", image: "#4b2e83"}},
            {name: "Prusa Orange", colors: {primary: "#fa6831", progress: "#00a878", warning: "#ffb000", error: "#dc3545", image: "#fa6831"}},
            {name: "Ocean Blue", colors: {primary: "#1976d2", progress: "#00a6a6", warning: "#ffb300", error: "#e53935", image: "#124e78"}},
            {name: "Forest", colors: {primary: "#2e7d32", progress: "#43a047", warning: "#f9a825", error: "#c62828", image: "#1b5e20"}},
            {name: "High Contrast", colors: {primary: "#ffffff", progress: "#00ff66", warning: "#ffdd00", error: "#ff3030", image: "#d0d0d0"}}
        ];
        ko.utils.arrayForEach(self.themePresets, function (preset) {
            preset.swatches = self.themeKeys.map(function (entry) { return preset.colors[entry.key]; });
        });
        self.toolmapNotice = null;
        self.toolmapNoticeKey = "";
        self.firmwareRecoveryNotice = null;
        self.firmwareRecoveryNoticeKey = "";
        self.lightSnapshotKey = "";
        self.chamberLightLastPressAt = 0;
        self.chamberLightTemporary = ko.observable(false);
        self.chamberLightLatchPending = ko.observable(false);
        self.chamberLightLatchPendingTimer = null;
        self.chamberLightRefreshTimers = [];
        self.persistentLightProfiles = [
            makeLightProfile("screen", "Screen", 20, 20, 100, 60),
            makeLightProfile("chamber", "Chamber", 20, 20, 100, 100),
            makeLightProfile("status", "Status", 20, 20, 100, 100)
        ];
        // Only reset this persistent form when a different firmware request
        // arrives; routine websocket snapshots must not erase in-progress edits.
        self.pendingSpoolKey = "";
        self.spoolSelectionKey = "";
        var coreRenderPending = false;
        self.newSpoolName = ko.observable("");
        self.newSpoolVendor = ko.observable("");
        self.newSpoolMaterial = ko.observable("PLA");
        self.newSpoolColor = ko.observable("#808080");
        self.newSpoolColorName = ko.observable("");
        self.newSpoolWeight = ko.observable(1000);
        self.newSpoolNozzle = ko.observable(215);
        self.newSpoolBed = ko.observable(60);

        self.connectionText = ko.pureComputed(function () {
            var value = self.state();
            if (!value.connected) return "Printer disconnected";
            if (!value.supported) return "RME protocol not detected";
            return value.session && value.session.active ? "RME session active" : "RME firmware detected";
        });
        self.connectionClass = ko.pureComputed(function () {
            var value = self.state();
            return value.supported ? "label-success" : (value.connected ? "label-warning" : "label-default");
        });
        self.activeTool = ko.pureComputed(function () { return self.state().active_tool || {}; });
        self.activeToolVisible = ko.pureComputed(function () {
            return !!self.state().supported && self.activeTool().logical !== null && self.activeTool().logical !== undefined;
        });
        self.activeToolColor = ko.pureComputed(function () {
            var color = self.activeTool().color;
            return typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color) ? color : "#808080";
        });
        self.activeToolText = ko.pureComputed(function () {
            var tool = self.activeTool();
            if (tool.logical === null || tool.logical === undefined) {
                return self.mmuDetected() ? "MMU idle" : "Active extruder not reported yet";
            }
            var logical = Number(tool.logical);
            var physical = tool.physical === null || tool.physical === undefined ? logical : Number(tool.physical);
            var label = "Extruder T" + logical;
            if (physical !== logical) label += " → physical T" + physical;
            if (tool.material && tool.material !== "---") label += " · " + tool.material;
            if (tool.color_name && tool.color_name !== "None") label += " · " + tool.color_name;
            return label;
        });

        var workflowNames = {
            indx: "INDX",
            indx_tool_detection: "INDX tool detection",
            indx_slot_selection: "INDX dock selection",
            indx_tool_change: "INDX tool change",
            indx_dock_calibration: "INDX dock calibration",
            indx_tool_offset_calibration: "INDX tool offset calibration",
            indx_nozzle_cleaner_calibration: "INDX nozzle cleaner calibration",
            mmu: "MMU filament handling",
            tool_change: "Tool change / pickup",
            filament_runout: "Filament runout",
            filament_movement: "Filament not moving",
            extrusion_flow_limit: "Extrusion flow-pressure limit",
            stuck_filament: "Stuck filament recovery",
            pressure_advance: "Pressure advance calibration",
            probing: "Bed probing",
            heating: "Heating",
            chamber_temperature: "Waiting for chamber temperature",
            firmware_update: "Firmware update",
            waste_bin: "Purge bucket / waste bin",
            filament_load: "Loading filament",
            filament_unload: "Unloading filament",
            chamber_vent: "Chamber vent movement",
            filtration: "Chamber filtration",
            printer: "Printer workflow"
        };
        self.workflow = ko.pureComputed(function () { return self.state().workflow || {}; });
        self.pauseReasonText = ko.pureComputed(function () {
            var pause = self.state().pause || {};
            if (!self.state().connected || !self.state().supported || !pause.active || !pause.reason) return "";
            if (["unreported", "unknown"].indexOf(String(pause.source || "").toLowerCase()) >= 0
                    || /^(unknown|reason unknown|reason not reported by printer or octoprint)[.!]?$/i.test(String(pause.reason).trim())) return "";
            return "Print paused: " + pause.reason;
        });
        self.workflowVisible = ko.pureComputed(function () {
            self.tick();
            var workflow = self.workflow();
            var state = String(workflow.state || "").toLowerCase();
            var terminal = ["canceled", "cancelled", "closed", "complete", "completed", "idle", "skipped", "stopped"];
            if (!workflow.workflow || terminal.indexOf(state) >= 0) return false;
            if (Number(workflow.legacy_expires_at || 0) && Date.now() / 1000 > Number(workflow.legacy_expires_at)) return false;
            return !(workflow.workflow === "chamber_vent" && state === "open" && Number(workflow.progress) >= 100);
        });
        self.workflowTitle = ko.pureComputed(function () {
            var key = self.workflow().workflow;
            return workflowNames[key] || (key ? key.replace(/_/g, " ") : "Printer activity");
        });
        self.workflowState = ko.pureComputed(function () {
            var state = self.workflow().state || "active";
            return state.charAt(0).toUpperCase() + state.slice(1);
        });
        self.workflowMessage = ko.pureComputed(function () {
            var workflow = self.workflow();
            var message = workflow.message || self.workflowTitle();
            if (workflow.workflow === "indx_tool_offset_calibration" && workflow.phase) {
                message += " · " + workflow.phase.replace(/_/g, " ");
            }
            var recovery = workflow.recovery || {};
            return recovery.message ? message + " · Recovery: " + recovery.message : message;
        });
        self.workflowProgress = ko.pureComputed(function () {
            var workflow = self.workflow();
            var recovery = workflow.recovery || {};
            return isFinite(Number(recovery.progress)) ? recovery.progress : workflow.progress;
        });
        self.workflowPointText = ko.pureComputed(function () {
            var workflow = self.workflow();
            if (workflow.workflow !== "probing") return null;
            // These are explicit firmware counts, never reconstructed from %.
            var points = /\b(\d+)\/(\d+) points\b/.exec(workflow.message || "");
            if (!points) return null;
            var current = Number(points[1]), total = Number(points[2]);
            return total > 0 && total <= 65535 && current <= total ? current + "/" + total : null;
        });
        self.workflowIndeterminate = ko.pureComputed(function () { return !isFinite(Number(self.workflowProgress())); });
        self.workflowWidth = ko.pureComputed(function () {
            var progress = Number(self.workflowProgress());
            return isFinite(progress) ? Math.max(0, Math.min(100, progress)) + "%" : "100%";
        });
        self.workflowTiming = ko.pureComputed(function () {
            self.tick();
            var started = Number(self.workflow().phase_started_at || self.workflow().received_at || 0) * 1000;
            if (!started) return "";
            var seconds = Math.max(0, Math.floor((Date.now() - started) / 1000));
            var progress = self.workflowProgress();
            return "Phase active for " + formatDuration(seconds) + (isFinite(Number(progress)) ? " · " + progress + "%" : "");
        });

        self.prompt = ko.pureComputed(function () { return self.state().prompt || {}; });
        self.hasFirmwarePrompt = ko.pureComputed(function () { return self.prompt().kind === "firmware"; });
        self.hasPreflight = ko.pureComputed(function () { return self.prompt().kind === "preflight"; });
        self.preflightActions = ko.pureComputed(function () {
            var p = self.prompt();
            if (p.kind !== "preflight") return [];
            var labels = {abort: "Cancel print", continue: "Continue", empty: "Empty bucket",
                ignore: "Ignore for this print", done: "Bucket emptied and installed",
                print: p.stage === "bucket" ? "Print with monitoring" : "Print anyway"};
            return (p.actions || []).map(function (action) {
                return {label: labels[action], data: {id: p.preflight_id, stage: p.stage, action: action}};
            });
        });
        self.respondPreflight = function (entry) {
            self.command("respond_preflight", entry.data);
        };
        self.showPreflight = function () {
            if (self.hasPreflight()) $("#rme-print-check").modal("show");
        };
        self.hasToolmapPrompt = ko.pureComputed(function () { return self.prompt().kind === "toolmap"; });
        self.promptMessage = ko.pureComputed(function () { return self.prompt().message || "Printer action required"; });
        self.promptActions = ko.pureComputed(function () { return self.prompt().actions || []; });
        self.indxSlots = ko.pureComputed(function () {
            if (!self.prompt().slot_selection) return [];
            var count = Number((self.state().machine || {}).tool_capacity) || 0;
            return Array.from({length: Math.min(8, count)}, function (_, slot) {
                return {slot: slot, label: "Dock " + (slot + 1) + " (T" + slot + ")"};
            });
        });
        self.toolmapTimeoutText = ko.pureComputed(function () {
            self.tick();
            var prompt = self.prompt();
            if (prompt.kind !== "toolmap") return "";
            if (prompt.timer_paused) return "Timeout paused because you started interacting.";
            if (!prompt.deadline) return "No automatic timeout is configured.";
            var remaining = Math.max(0, Math.ceil(Number(prompt.deadline) - Date.now() / 1000));
            return "Current mapping will be kept in " + formatDuration(remaining) + " unless you interact.";
        });
        // KO's default comparer treats every object as changed, even when
        // reconciliation retained its identity. Stop unrelated telemetry from
        // invalidating the inventory and every tool's spool-choice list.
        function snapshotSelector(read) {
            var selected = ko.pureComputed(read);
            selected.equalityComparer = function (left, right) { return left === right; };
            return selected;
        }
        var emptySnapshot = {}, emptyRows = [];
        self.spoolmanager = snapshotSelector(function () { return self.state().spoolmanager || emptySnapshot; });
        self.externalSpoolProvider = ko.pureComputed(function () {
            return ["spoolmanager", "spoolman"].indexOf(String(self.spoolmanager().provider || "").toLowerCase()) >= 0;
        });
        self.spoolManagerProvider = ko.pureComputed(function () {
            return String(self.spoolmanager().provider || "").toLowerCase() === "spoolmanager";
        });
        self.internalSpoolProvider = ko.pureComputed(function () {
            return self.spoolmanager().provider === "internal";
        });
        self.spoolOwnershipText = ko.pureComputed(function () {
            var provider = String(self.spoolmanager().provider || "").toLowerCase();
            if (provider === "spoolmanager") return "Spools managed by SpoolManager";
            if (provider === "spoolman") return "Spools managed by Spoolman";
            return "Spools managed by RME Compatibility";
        });
        self.mappingProviderName = ko.pureComputed(function () {
            var provider = String(self.spoolmanager().provider || "internal").toLowerCase();
            if (provider === "spoolmanager") return "SpoolManager";
            if (provider === "spoolman") return "Spoolman";
            return "RME inventory";
        });
        self.spoolmanagerStatus = ko.pureComputed(function () {
            var spool = self.spoolmanager();
            var provider = spool.provider ? spool.provider + ": " : "";
            return provider + (spool.error || spool.status || "not checked");
        });
        self.publishedSpools = ko.pureComputed(function () { return self.spoolmanager().published || []; });
        self.inventorySpools = snapshotSelector(function () { return self.spoolmanager().inventory || emptyRows; });
        // Mapping must never look like the provider has fewer spools than it
        // really does.  Start with the complete inventory and let operators
        // explicitly narrow it when that is useful.
        self.selectedSpools = ko.pureComputed(function () { return self.spoolmanager().selected || []; });
        self.loadedFilaments = ko.pureComputed(function () { return self.state().loaded_filaments || []; });
        self.pendingNewSpool = ko.pureComputed(function () { return self.spoolmanager().pending_new || null; });
        self.pendingNewSpools = ko.pureComputed(function () {
            var spool = self.spoolmanager();
            if (spool.pending_new_queue && spool.pending_new_queue.length) {
                return spool.pending_new_queue.slice().sort(function (left, right) {
                    return Number(left.tool) - Number(right.tool);
                });
            }
            return spool.pending_new ? [spool.pending_new] : [];
        });
        self.pendingProviderSync = ko.pureComputed(function () {
            return self.spoolmanager().pending_provider_sync || null;
        });
        self.stats = ko.pureComputed(function () { return self.state().stats || {}; });
        self.storage = ko.pureComputed(function () { return self.state().storage || {}; });
        self.storageEntries = ko.pureComputed(function () { return self.storage().entries || []; });
        self.storageFilter = ko.observable("");
        self.storageSelectedPaths = ko.observableArray([]);
        self.storageBatchBusy = ko.observable(false);
        self.storageVisibleEntries = ko.pureComputed(function () {
            var query = self.storageFilter().toLowerCase();
            return self.storageEntries().filter(function (entry) {
                return String(entry.name || "").toLowerCase().indexOf(query) >= 0;
            });
        });
        self.storageSelectedEntries = ko.pureComputed(function () {
            return self.storageEntries().filter(function (entry) {
                return self.storageSelectedPaths().indexOf(entry.path) >= 0;
            });
        });
        self.storageAllSelected = ko.pureComputed({
            read: function () {
                var entries = self.storageVisibleEntries();
                return entries.length > 0 && entries.every(function (entry) {
                    return self.storageSelectedPaths().indexOf(entry.path) >= 0;
                });
            },
            write: function (selected) {
                var paths = self.storageVisibleEntries().map(function (entry) { return entry.path; });
                self.storageSelectedPaths(selected ? paths : []);
            }
        });
        self.storage.subscribe(function (storage) {
            var paths = (storage.entries || []).map(function (entry) { return entry.path; });
            self.storageSelectedPaths(self.storageSelectedPaths().filter(function (path) { return paths.indexOf(path) >= 0; }));
        });
        self.storageDownloadJob = ko.pureComputed(function () { return self.storage().download || {}; });
        self.storageDownloadWidth = ko.pureComputed(function () {
            return Math.max(0, Math.min(100, Number(self.storageDownloadJob().progress) || 0)) + "%";
        });
        self.storageDownloadActive = ko.pureComputed(function () {
            return ["queued", "downloading"].indexOf(self.storageDownloadJob().status) >= 0;
        });
        self.storageDownloads = ko.pureComputed(function () {
            return (self.storage().downloads || []).slice().reverse();
        });
        self.storageDownloadSummary = ko.pureComputed(function () {
            var job = self.storageDownloadJob();
            if (!job.id) return "";
            if (job.status === "queued") return "Waiting for the printer transfer queue…";
            if (job.status === "downloading") {
                return (job.name || "Printer file") + " · " + formatBytes(job.offset || 0) +
                    " of " + formatBytes(job.size || 0);
            }
            if (job.status === "error") return job.error || "Download failed";
            return (job.name || "Printer file") + " is stored safely on the Pi.";
        });
        self.storageStatus = ko.pureComputed(function () {
            var storage = self.storage();
            var text = storage.error || storage.status || "not checked";
            if (storage.progress !== null && storage.progress !== undefined) text += " · " + storage.progress + "%";
            return text;
        });
        self.storageParentVisible = ko.pureComputed(function () { return self.storage().path !== "/"; });
        self.formatStat = function (key, value) {
            var number = Number(value);
            if (!Number.isFinite(number)) return String(value);
            if (/_m$/.test(key)) return formatDistance(number);
            if (/_s$/.test(key)) return formatDurationLong(number);
            return number.toLocaleString();
        };
        self.statsRows = ko.pureComputed(function () {
            var values = self.stats().values || {};
            return Object.keys(values).sort().map(function (key) {
                var label = key.replace(/_(m|s)$/, "").replace(/_/g, " ");
                label = label.charAt(0).toUpperCase() + label.slice(1);
                return {key: key, label: label, value: self.formatStat(key, values[key])};
            });
        });
        self.currentThemeRows = ko.pureComputed(function () {
            var theme = self.state().theme || {};
            return self.themeKeys.filter(function (entry) {
                return theme[entry.key] !== undefined;
            }).map(function (entry) {
                return {label: entry.label, color: toHexColor(theme[entry.key])};
            });
        });
        self.currentLightsText = ko.pureComputed(function () {
            var light = self.state().light || {};
            var live = light.live || {};
            var values = [];
            if (live.state) {
                values.push(String(live.state).replace(/_/g, " "));
                if (Number(live.screen) >= 0) values.push("screen " + live.screen + "%");
                if (Number(live.chamber) >= 0) values.push("chamber " + live.chamber + "%");
            } else {
                if (Number(light.screen_print) >= 0) values.push("screen " + light.screen_print + "%");
                if (Number(light.chamber_print) >= 0) values.push("chamber " + light.chamber_print + "%");
            }
            if (light.status_print !== undefined && Number(light.status_print) >= 0) values.push("print status " + light.status_print + "%");
            return values.length ? values.join(" · ") : "Not reported yet";
        });
        self.chamberLightAvailable = ko.pureComputed(function () {
            var state = self.state();
            var light = state.light || {};
            var live = light.live || {};
            return !!state.connected && !!state.supported && !!Number(light.chamber_supported) &&
                Object.prototype.hasOwnProperty.call(live, "hold");
        });
        self.chamberLightReportedOn = ko.pureComputed(function () {
            if (self.tuneAvailable()) return self.tuneLight() > 0;
            var live = (self.state().light || {}).live || {};
            // Brightness is authoritative across Active, Idle, and any future
            // firmware lighting state. The state name describes why the light
            // is on; the chamber output tells the user whether it is on.
            return Number(live.chamber) > 0;
        });
        self.chamberLightOn = ko.pureComputed(function () {
            if (self.tuneAvailable()) return self.tuneLight() > 0;
            // The firmware snapshot is authoritative, including lighting
            // entered from the printer itself or another host. Keep the local
            // flag only as optimistic feedback while its reply is in flight.
            return self.chamberLightTemporary() || self.chamberLightReportedOn() || self.chamberLightHeld();
        });
        self.chamberLightHeld = ko.pureComputed(function () {
            if (self.tuneAvailable()) return self.tuneLight() === 2;
            var live = (self.state().light || {}).live || {};
            return Number(live.hold) > 0 || self.chamberLightLatchPending();
        });
        self.chamberLightTitle = ko.pureComputed(function () {
            if (self.chamberLightDisabled()) return self.chamberLightBlockedReason();
            if (self.tuneAvailable()) {
                var stale = self.tick() - Number(self.tune().updated || 0) * 1000 >= 15000;
                return "Chamber light: " + (["Off", "On", "Locked"][self.tuneLight()] || "Unknown") +
                    (stale ? " (last reported; awaiting printer update)" : "") +
                    (self.pendingLight() ? " (syncing)" : "") +
                    (self.chamberLightPrinterBusy() ? "; press to toggle" : "; press to toggle, or select Locked in Control");
            }
            if (self.chamberLightHeld()) return "Chamber light latched on; press to turn off";
            return self.chamberLightOn() ?
                "Chamber light temporarily on; double-press within two seconds to latch, or press later to turn off" :
                "Press for temporary chamber light; double-press to latch";
        });
        self.chamberLightIconClass = ko.pureComputed(function () {
            if (self.chamberLightHeld()) return "fas fa-lightbulb rme-chamber-light-bulb-latched";
            return self.chamberLightOn() ? "fas fa-lightbulb" : "far fa-lightbulb";
        });
        self.lightPolicyText = ko.pureComputed(function () {
            var policy = (self.state().light || {}).policy || {};
            var values = [];
            if (policy.activity_timeout_s !== undefined) values.push("activity " + formatDurationLong(policy.activity_timeout_s));
            if (policy.event_timeout_s !== undefined) values.push("event " + formatDurationLong(policy.event_timeout_s));
            if (policy.off_timeout_s !== undefined) values.push("off " + formatDurationLong(policy.off_timeout_s));
            if (policy.status_finished_hold_s !== undefined) values.push("finished status " + formatDurationLong(policy.status_finished_hold_s));
            if (policy.door_holds_active !== undefined) values.push(Number(policy.door_holds_active) ? "door keeps lights active" : "door hold disabled");
            if (policy.post_print_hold !== undefined) values.push(Number(policy.post_print_hold) ? "post-print hold enabled" : "post-print hold disabled");
            return values.join(" · ");
        });
        self.navbarTransfer = ko.pureComputed(function () {
            var state = self.state();
            var firmware = state.firmware || {};
            var release = state.firmware_releases || {};
            var storage = state.storage || {};
            var partial = storage.partial || null;
            var download = storage.download || {};
            var firmwareStatuses = ["queued", "canceling", "starting", "uploading", "verifying", "flash_queued", "flashing", "restarting", "reconnected"];
            var progress;
            function numericProgress(value) {
                if (value === null || value === undefined || value === "") return null;
                var number = Number(value);
                return isFinite(number) ? number : null;
            }
            if (self.piUploadActive()) {
                progress = Number(self.piUploadProgress());
                return {
                    active: true, icon: "fa-microchip", title: "Firmware upload",
                    summary: "Firmware → Pi · " + Math.round(progress || 0) + "%",
                    detail: "Uploading firmware to OctoPrint", progress: progress
                };
            }
            if (firmwareStatuses.indexOf(String(firmware.status || "")) >= 0) {
                progress = numericProgress(firmware.progress);
                var firmwareLabels = {
                    queued: "Firmware queued", canceling: "Canceling firmware transfer",
                    starting: "Starting firmware transfer", uploading: "Firmware → printer",
                    verifying: "Verifying firmware", flash_queued: "Firmware flash queued",
                    flashing: "Flashing firmware",
                    restarting: "Printer restarting",
                    reconnected: "Printer reconnected"
                };
                var firmwareLabel = firmwareLabels[firmware.status] || "Firmware update";
                return {
                    active: true, icon: "fa-microchip", title: "Firmware update",
                    summary: firmwareLabel + (progress !== null ? " · " + Math.round(progress) + "%" : ""),
                    detail: firmware.filename || firmwareLabel,
                    progress: progress
                };
            }
            if (release.status === "downloading") {
                progress = numericProgress(release.progress);
                return {
                    active: true, icon: "fa-download", title: "Firmware download",
                    summary: "GitHub → Pi" + (progress !== null ? " · " + Math.round(progress) + "%" : ""),
                    detail: release.filename || "Downloading release firmware", progress: progress
                };
            }
            if (partial && partial.status !== "deferred") {
                return {
                    active: true, icon: "fa-upload", title: "Interrupted upload",
                    summary: partial.status === "discarding" ? "Discarding printer partial" :
                        (partial.status === "queued" ? "Resume queued" : "Upload interrupted · action required"),
                    detail: partial.remote_path || "Interrupted printer upload",
                    progress: null
                };
            }
            if (["queued", "downloading"].indexOf(String(download.status || "")) >= 0) {
                progress = numericProgress(download.progress);
                return {
                    active: true, icon: "fa-download", title: "File download",
                    summary: (download.status === "queued" ? "Download queued" : "Printer → Pi") +
                        (progress !== null ? " · " + Math.round(progress) + "%" : ""),
                    detail: download.name || "Downloading printer file",
                    progress: progress
                };
            }
            if (storage.status === "uploading") {
                progress = numericProgress(storage.progress);
                return {
                    active: true, icon: "fa-upload", title: "File upload",
                    summary: "File → printer" + (progress !== null ? " · " + Math.round(progress) + "%" : ""),
                    detail: "Verified printer USB transfer",
                    progress: progress
                };
            }
            if (self.storageUploadActive()) {
                progress = Number(self.storageUploadProgress());
                return {
                    active: true, icon: "fa-upload", title: "File upload",
                    summary: "File → OctoPrint · " + Math.round(progress || 0) + "%",
                    detail: (self.pendingStorageUpload() || {}).name || "Uploading file",
                    progress: progress
                };
            }
            return {active: false, icon: "", title: "", summary: "", detail: "", progress: null};
        });
        self.navbarTransferActive = ko.pureComputed(function () { return !!self.navbarTransfer().active; });
        self.chamberLightPrinterBusy = ko.pureComputed(function () {
            var stateName = String(ko.unwrap(self.printerState.stateString) || "").toLowerCase();
            var localPrint = self.tune().printing === undefined ?
                /^(PRINTING|PAUSED|PAUSING|RESUMING)$/.test(String((self.state().session || {}).printer_state || "")) : Number(self.tune().printing) === 1;
            return !!(
                localPrint ||
                ko.unwrap(self.printerState.isPrinting) ||
                ko.unwrap(self.printerState.isPausing) ||
                ko.unwrap(self.printerState.isResuming) ||
                ko.unwrap(self.printerState.isCancelling) ||
                /^(starting|printing|pausing|paused|resuming|cancelling|finishing)/.test(stateName)
            );
        });
        self.chamberLightBlockedReason = ko.pureComputed(function () {
            if ((self.state().lock || {}).locked) return "Printer is locked";
            if (self.tuneAvailable() && self.tuneLight() < 0) return "Waiting for printer lighting state";
            if (!self.tuneAvailable() && self.chamberLightPrinterBusy()) return "This firmware does not support light control while printing";
            if (self.transportRecoveryRequired()) return "Chamber light control is unavailable until the RME transport recovers";
            if (self.navbarTransferActive()) return "Chamber light control is unavailable during an RME transfer";
            return "Chamber light control is unavailable";
        });
        self.chamberLightBlocked = ko.pureComputed(function () {
            if (!self.state().connected || !self.state().supported) return true;
            if (self.tuneAvailable()) return !self.tuneLightingEnabled();
            return (self.chamberLightPrinterBusy() && !self.tuneAvailable()) || self.transportRecoveryRequired() || self.navbarTransferActive();
        });
        self.chamberLightDisabled = ko.pureComputed(function () {
            // Modern lighting overrides remain available during prints.
            // Transfers, recovery and the printer lock still block commands.
            return self.chamberLightBlocked();
        });
        self.navbarTransferWidth = ko.pureComputed(function () {
            var value = self.navbarTransfer().progress;
            var progress = value === null || value === undefined ? NaN : Number(value);
            return isFinite(progress) ? Math.max(0, Math.min(100, progress)) + "%" : "100%";
        });
        self.navbarTransferIndeterminate = ko.pureComputed(function () {
            var value = self.navbarTransfer().progress;
            return value === null || value === undefined || !isFinite(Number(value));
        });
        self.navbarTransferPercentText = ko.pureComputed(function () {
            if (!self.navbarTransferActive() || self.navbarTransferIndeterminate()) return "";
            return Math.round(Number(self.navbarTransfer().progress)) + "%";
        });
        self.mmuDetected = ko.pureComputed(function () {
            var machine = self.state().machine || {};
            var workflow = self.workflow();
            var values = self.stats().values || {};
            // mmu_changes is emitted as zero on every firmware target. Only
            // HAS_MMU-only failure fields are positive hardware evidence.
            var statsEvidence = Object.keys(values).some(function (key) {
                return /^(mmu_load_|mmu_general_)/.test(key);
            });
            return workflow.workflow === "mmu" || statsEvidence ||
                (Number(machine.logical_tools || 0) > 1 && Number(machine.hotends || 0) === 1);
        });
        self.multiToolDetected = ko.pureComputed(function () {
            return Number((self.state().machine || {}).logical_tools || 0) > 1;
        });
        self.navbarVisible = ko.pureComputed(function () {
            // Keep a small health indicator present even before discovery. If
            // this item is visible, the plugin assets and view model loaded;
            // richer tool and MMU data appears after firmware discovery.
            self.state();
            return true;
        });
        self.navbarMmuActive = ko.pureComputed(function () {
            return self.workflow().workflow === "mmu" && self.workflowVisible();
        });
        self.navbarMmuActionable = ko.pureComputed(function () {
            return self.hasToolmapPrompt() || self.hasFirmwarePrompt();
        });
        self.navbarModeText = ko.pureComputed(function () {
            if (self.hasPreflight()) return self.preflightActions().length ? "Review print checks" : "Checking print";
            if (self.transportRecoveryRequired()) return "Printer reboot required";
            if (self.hasToolmapPrompt()) return "Tool mapping required";
            if (self.hasFirmwarePrompt()) return "Printer action required";
            if (self.navbarTransferActive()) return self.navbarTransfer().title;
            if (!self.state().supported) return "RME Compatibility";
            return self.mmuDetected() ? "RME MMU" : "RME multi-tool";
        });
        self.navbarMmuText = ko.pureComputed(function () {
            var workflow = self.workflow();
            if (self.transportRecoveryRequired()) return "RME transmission locked for safety";
            if (self.navbarTransferActive()) return self.navbarTransfer().detail;
            if (!self.state().supported) return self.connectionText();
            if (self.hasFirmwarePrompt()) return self.promptMessage();
            if (!self.navbarMmuActive()) return self.mmuDetected() ? "MMU idle" : "Multi-tool ready";
            var state = String(workflow.state || "active").replace(/_/g, " ");
            var label = workflow.message || state.charAt(0).toUpperCase() + state.slice(1);
            if (isFinite(Number(workflow.progress))) label += " · " + workflow.progress + "%";
            return label;
        });
        self.navbarCompactText = ko.pureComputed(function () {
            if (self.transportRecoveryRequired()) return "Reboot printer";
            if (self.hasToolmapPrompt()) return "Map tools to continue";
            if (self.hasFirmwarePrompt()) return "Action · " + self.promptMessage();
            if (self.navbarTransferActive()) {
                // Keep the percentage in its own non-shrinking navbar badge.
                // The descriptive label may ellipsize on narrow windows.
                return self.navbarTransfer().summary.replace(/\s*·\s*\d+%\s*$/, "");
            }
            if (!self.state().connected) return "RME · disconnected";
            if (!self.state().supported) return "RME · not detected";
            if (self.navbarMmuActive()) {
                var state = String(self.workflow().state || "active").replace(/_/g, " ");
                var phase = self.workflow().message || state.charAt(0).toUpperCase() + state.slice(1);
                return "MMU · " + phase + (isFinite(Number(self.workflow().progress)) ? " " + self.workflow().progress + "%" : "");
            }
            var tool = self.activeTool();
            if (tool.logical === null || tool.logical === undefined) {
                return self.mmuDetected() ? "MMU · idle" : "RME · ready";
            }
            var label = "T" + Number(tool.logical);
            if (tool.material && tool.material !== "---") label += " · " + tool.material;
            return label;
        });
        self.navbarTitle = ko.pureComputed(function () {
            if (self.transportRecoveryRequired()) {
                return "Printer reboot required; no RME commands will be sent";
            }
            if (self.hasToolmapPrompt()) {
                return "Print is waiting for tool mapping confirmation";
            }
            if (self.hasFirmwarePrompt()) {
                return self.promptMessage() + " · choose a recovery action from this menu";
            }
            if (self.navbarTransferActive()) {
                return self.navbarTransfer().summary + " · " + self.navbarTransfer().detail;
            }
            if (!self.state().supported) return self.connectionText();
            var details = self.activeToolText();
            return self.navbarMmuActive() ? details + " · " + self.navbarMmuText() : details;
        });
        self.navbarIconClass = ko.pureComputed(function () {
            if (self.transportRecoveryRequired()) return "fa-exclamation-triangle";
            if (self.hasToolmapPrompt()) return "fa-exclamation-triangle";
            if (self.hasFirmwarePrompt()) return "fa-exclamation-triangle";
            if (self.navbarTransferActive()) return self.navbarTransfer().icon;
            return self.mmuDetected() ? "fa-random" : "fa-tools";
        });
        self.navbarToolRows = ko.pureComputed(function () {
            var state = self.state();
            var machine = state.machine || {};
            var mapping = state.toolmap || {};
            var selected = {};
            var loaded = {};
            ko.utils.arrayForEach((state.spoolmanager || {}).selected || [], function (item) {
                selected[Number(item.tool)] = item;
            });
            ko.utils.arrayForEach(state.loaded_filaments || [], function (item) {
                loaded[Number(item.tool)] = item;
            });
            var active = self.activeTool().logical;
            var rows = [];
            for (var logical = 0; logical < Number(machine.logical_tools || 0); logical++) {
                // Printer-reported M865 loadout is authoritative; the active
                // inventory provider fills gaps while its sync is in flight.
                var item = loaded[logical] || selected[logical] || {};
                var physical = mapping.enabled && mapping.mapping && mapping.mapping[logical] !== undefined ?
                    Number(mapping.mapping[logical]) : logical;
                var material = item.material && item.material !== "---" ? item.material : "Unassigned";
                var colorName = item.color_name && item.color_name !== "None" ? item.color_name : "";
                var vendor = item.vendor || "";
                var color = typeof item.color === "string" && /^#[0-9a-f]{6}$/i.test(item.color) ? item.color : "#808080";
                rows.push({
                    logical: logical,
                    physical: physical,
                    label: "T" + logical + (physical !== logical ? " → T" + physical : ""),
                    details: material + (vendor ? " · " + vendor : "") + (colorName ? " · " + colorName : ""),
                    color: color,
                    active: active !== null && active !== undefined && Number(active) === logical
                });
            }
            return rows;
        });
        self.spoolLabel = function (spool) {
            var remaining = spool.remaining_weight;
            var availability = [];
            if (spool.is_active === false) availability.push("inactive");
            if (remaining !== null && remaining !== undefined && Number(remaining) <= 0) availability.push("empty");
            if (spool.is_template === true) availability.push("template profile");
            return (spool.material || "Unassigned") +
                (remaining === null || remaining === undefined ? "" : " · " + Number(remaining).toFixed(0) + " g left") +
                (availability.length ? " · " + availability.join(", ") : "");
        };
        self.loadedFilamentLabel = function (filament) {
            if (!filament) return "Nothing reported";
            // Profile/alias is an internal spool identity. Never fall back to
            // it for a visible material label, including unresolved records.
            var material = filament.material || filament.firmware_material || "";
            var profile = filament.firmware_profile || filament.profile || filament.firmware_alias;
            var internalAlias = material === profile && /^(?:[A-Z]{1,3}-[0-9A-Z]{3}|S[0-9A-Z]{6})$/.test(material);
            return material && !internalAlias ? material : "Unassigned";
        };
        self.openNativeSpoolSelector = function (row) {
            var provider = String(self.spoolmanager().provider || "").toLowerCase();
            var tool = Number(row && row.tool);
            if (!isFinite(tool) || tool < 0 || Math.floor(tool) !== tool) return;
            if (provider === "spoolmanager") {
                var spoolManagerElement = document.getElementById("sidebar_spool_select");
                var spoolManager = spoolManagerElement && ko.dataFor(spoolManagerElement);
                if (!spoolManager || typeof spoolManager.sidebarOpenSelectSpoolDialog !== "function") {
                    var overview = document.getElementById("tab_spoolOverview");
                    spoolManager = overview && ko.dataFor(overview);
                }
                if (spoolManager && typeof spoolManager.sidebarOpenSelectSpoolDialog === "function") {
                    var current = null;
                    var selected = typeof spoolManager.selectedSpoolsForSidebar === "function" ?
                        spoolManager.selectedSpoolsForSidebar() : [];
                    if (selected[tool]) current = ko.unwrap(selected[tool]);
                    spoolManager.sidebarOpenSelectSpoolDialog(tool, current || null);
                    return;
                }
            }
            if (provider === "spoolman") {
                var spoolmanElement = document.getElementById("sidebar_spoolman");
                var spoolman = spoolmanElement && ko.dataFor(spoolmanElement);
                if (spoolman && spoolman.templateApi &&
                        typeof spoolman.templateApi.handleOpenSpoolSelector === "function") {
                    spoolman.templateApi.handleOpenSpoolSelector(tool);
                    return;
                }
            }
            new PNotify({
                title: "Native spool selector unavailable",
                text: "Open the provider sidebar and use its spool selector, or choose a spool from this mapping row.",
                type: "notice"
            });
        };
        self.mappingSelectionLabel = function (row) {
            var selectedId = normalizeDatabaseId(row && row.selected && row.selected());
            if (selectedId === null) return "No spool selected";
            var spool = ko.utils.arrayFirst(self.inventorySpools(), function (item) {
                return normalizeDatabaseId(item.database_id) === selectedId;
            });
            return spool ? self.spoolLabel(spool) : "Selected spool " + selectedId;
        };
        self.hasDirtySpoolSelections = ko.pureComputed(function () {
            return !!self.pendingProviderSync() || !!ko.utils.arrayFirst(self.spoolSelectionRows(), function (row) {
                return row.dirty();
            });
        });

        self.firmwareFiles = ko.pureComputed(function () { return self.state().firmware_files || []; });
        self.releaseInfo = ko.pureComputed(function () { return self.state().firmware_releases || {}; });
        self.releaseAssets = ko.pureComputed(function () { return self.releaseInfo().assets || []; });
        self.selectedRelease = ko.observable();
        self.releaseBusy = ko.pureComputed(function () { return ["checking", "downloading"].indexOf(self.releaseInfo().status) >= 0; });
        self.releaseLabel = function (a) {
            return a.version + " — " + a.variant + " — " + ({current: "Installed checksum matches", different: "Different from installed firmware", unknown: "Installed checksum unknown"}[a.comparison]);
        };
        self.checkFirmwareReleases = function () {
            self.command("check_firmware_releases", {variant: ko.unwrap(self.settings.settings.plugins.rme_compatibility.firmware_variant) || ""});
        };
        self.downloadFirmwareRelease = function () {
            var asset = ko.utils.arrayFirst(self.releaseAssets(), function (a) { return a.id === self.selectedRelease(); });
            if (!asset || !window.confirm("Download " + asset.name + " to this Pi? It will NOT flash automatically. Use the existing Upload and flash controls after the download completes.")) return;
            self.command("download_firmware_release", {id: asset.id, variant: asset.variant});
        };
        self.useDownloadedFirmware = function () { self.selectedFirmware(self.releaseInfo().filename); };
        self.firmwareLabel = function (file) { return file.name + " (" + formatBytes(file.size) + ")"; };
        self.firmware = ko.pureComputed(function () { return self.state().firmware || {}; });
        self.partialTransfer = ko.pureComputed(function () {
            return (self.state().storage || {}).partial || null;
        });
        self.partialRecoveryActive = ko.pureComputed(function () {
            var partial = self.partialTransfer();
            return !!partial && partial.recovery_active === true;
        });
        self.transferRecoveryVisible = ko.pureComputed(function () {
            return self.firmwareBusy() || !!self.partialTransfer() || self.transportRecoveryRequired() || !!self.firmwareError();
        });
        self.canRecoverPartial = ko.pureComputed(function () {
            return self.state().connected && self.state().supported && !self.transportRecoveryRequired() &&
                !self.firmwareBusy() && !self.partialRecoveryActive();
        });
        self.partialTransferSummary = ko.pureComputed(function () {
            var partial = self.partialTransfer();
            if (!partial) return "";
            var label = partial.remote_path || "printer upload";
            var detail = formatBytes(partial.size || 0) + " · " + (partial.transport || "negotiated transport");
            if (!partial.source_available) detail += " · source unavailable";
            return label + " — " + detail;
        });
        self.firmwareProgress = ko.pureComputed(function () { return Number(self.firmware().progress || 0) + "%"; });
        self.piUploadWidth = ko.pureComputed(function () {
            return Math.max(0, Math.min(100, Number(self.piUploadProgress()) || 0)) + "%";
        });
        self.piUploadStatus = ko.pureComputed(function () {
            if (!self.piUploadActive()) return "";
            var progress = Math.round(Number(self.piUploadProgress()) || 0);
            return progress < 100 ? "Uploading to Pi · " + progress + "%" : "Upload sent · saving on Pi…";
        });
        self.firmwareBusy = ko.pureComputed(function () {
            return ["queued", "canceling", "starting", "uploading", "verifying"].indexOf(self.firmware().status) >= 0;
        });
        self.firmwareActive = ko.pureComputed(function () {
            return self.firmwareBusy() || ["ready", "flash_queued", "flashing", "restarting", "reconnected"].indexOf(self.firmware().status) >= 0;
        });
        self.firmwareError = ko.pureComputed(function () {
            return self.firmware().status === "error" ? (self.firmware().error || "") : "";
        });
        self.firmwareStatus = ko.pureComputed(function () {
            var fw = self.firmware();
            if (fw.recovery_required) return "Communication locked. Power-cycle the printer, then confirm the reboot below. No RME commands or printer file actions will be sent until recovery is confirmed.";
            if (!fw.status || fw.status === "idle") return "No firmware candidate uploaded.";
            if (fw.status === "queued") return "Waiting for the printer USB queue; no firmware bytes have been sent yet.";
            if (fw.status === "canceling") return "Canceling the queued transfer before any firmware bytes are sent.";
            if (fw.status === "ready") return "Firmware candidate verified as protected FWUPD.RME. It is not armed for the bootloader; use Flash and reboot to request installation.";
            if (fw.status === "flash_queued") return "Flash command queued; waiting for the printer to confirm the bootloader restart.";
            if (fw.status === "flashing") return "Bootloader handoff requested; the printer should reboot.";
            if (fw.status === "restarting") return "Printer confirmed the firmware restart. OctoPrint disconnected cleanly and will retry the connection automatically for three minutes.";
            if (fw.status === "reconnected") return "Printer reconnected after the firmware update. Refreshing firmware state…";
            if (fw.status === "reconnect_timeout") return "The firmware restart reconnect window ended. Use OctoPrint's Connect button to reconnect manually.";
            if (fw.status === "uploading") return "Sending " + formatBytes(fw.offset || 0) + " of " + formatBytes(fw.size || 0) +
                (fw.flash_after_stage ? "; flashing automatically after verification." : ".");
            if (fw.status === "verifying" && fw.flash_after_stage) return "Verifying on printer; flash will start automatically after success.";
            return fw.status.charAt(0).toUpperCase() + fw.status.slice(1) + ".";
        });
        self.canStage = ko.pureComputed(function () {
            return !!self.selectedFirmware() && self.state().supported &&
                !self.transportRecoveryRequired() && !self.partialTransfer() &&
                !self.firmwareBusy() && ["flash_queued", "flashing", "restarting"].indexOf(self.firmware().status) < 0;
        });
        self.canFlash = ko.pureComputed(function () { return !self.transportRecoveryRequired() && ["ready", "staged"].indexOf(self.firmware().status) >= 0; });
        self.canUnstage = ko.pureComputed(function () { return ["ready", "staged"].indexOf(self.firmware().status) >= 0; });

        self.hasMachine = ko.pureComputed(function () {
            var machine = self.state().machine || {};
            return machine.x_max !== undefined && machine.logical_tools !== undefined;
        });
        self.machineSummary = ko.pureComputed(function () {
            var m = self.state().machine || {};
            if (!self.hasMachine()) return "";
            return (Number(m.x_max) - Number(m.x_min)) + " × " +
                (Number(m.y_max) - Number(m.y_min)) + " × " +
                (Number(m.z_max) - Number(m.z_min)) + " mm · " +
                m.logical_tools + " logical tool" + (Number(m.logical_tools) === 1 ? "" : "s");
        });
        self.lockSummary = ko.pureComputed(function () {
            var lock = self.state().lock || {};
            if (!Number(lock.enabled)) return "disabled";
            return Number(lock.locked) ? "locked" : "unlocked";
        });

        self.command = function (command, data) {
            return OctoPrint.simpleApiCommand("rme_compatibility", command, data || {})
                .done(self.acceptState)
                .fail(function (xhr) {
                    new PNotify({title: "RME command failed", text: responseError(xhr), type: "error", hide: false});
                });
        };
        // Provider reconciliation is shown inline, never as a popup or an
        // automatically opened mapping page. Repeated provider events must not
        // navigate away from the operator or trigger inventory-refresh loops.
        self.canSyncFilaments = ko.pureComputed(function () {
            return !!ko.unwrap(self.loginState.isUser) && self.state().connected &&
                self.state().supported && !self.chamberLightPrinterBusy() &&
                !self.navbarTransferActive() && !self.transportRecoveryRequired();
        });
        self.updateToolmapNotice = function (prompt) {
            var key = prompt && prompt.kind === "toolmap" ?
                [prompt.job_id || prompt.updated, prompt.count].join(":") : "";
            if (key === self.toolmapNoticeKey) return;
            if (self.toolmapNotice && typeof self.toolmapNotice.remove === "function") {
                self.toolmapNotice.remove();
            }
            self.toolmapNotice = null;
            self.toolmapNoticeKey = key;
            var settings = (((self.settings || {}).settings || {}).plugins || {}).rme_compatibility || {};
            if (key && (prompt.spooljoin_review || ko.unwrap(settings.prompt_toolmap_on_print) !== false)) {
                self.showToolMapping();
            } else {
                $("#rme-tool-mapping").modal("hide");
            }
        };
        self.updateFirmwareRecoveryNotice = function (workflow, prompt) {
            workflow = workflow || {};
            prompt = prompt || {};
            var state = String(workflow.state || "").toLowerCase();
            var needsAction = workflow.type === "error" || state === "waiting";
            var actions = prompt.kind === "firmware" ? (prompt.actions || []) : [];
            var key = needsAction ? [workflow.workflow, state,
                workflow.code, workflow.message, actions.join(",")].join(":") : "";
            if (key === self.firmwareRecoveryNoticeKey) return;
            if (self.firmwareRecoveryNotice && typeof self.firmwareRecoveryNotice.remove === "function") {
                self.firmwareRecoveryNotice.remove();
            }
            self.firmwareRecoveryNotice = null;
            self.firmwareRecoveryNoticeKey = key;
            if (key) {
                var text = workflow.message || "The printer requires attention.";
                if (actions.length) text += " Available actions: " + actions.join(", ") + ".";
                text += " Use the RME top-bar menu to respond.";
                self.firmwareRecoveryNotice = new PNotify({
                    title: "Printer action required",
                    text: text,
                    type: "error",
                    hide: false,
                    animate: false,
                    text_escape: true,
                    nonblock: {nonblock: true}
                });
            }
        };
        self.acceptState = function (value) {
            if (!value) return;
            function newer(candidate, reference) {
                var a = candidate && candidate._snapshot, b = reference && reference._snapshot;
                return a && b && a.epoch === b.epoch && Number(a.revision) > Number(b.revision);
            }
            // HTTP command replies and WebSocket frames race. A late queued
            // snapshot must not rewind a completed transfer to 0%, nor may
            // it discard a newer completion frame waiting for animationFrame.
            if (newer(self.pendingStateSnapshot, value)) value = self.pendingStateSnapshot;
            if (newer(self.state(), value)) return;
            self.pendingStateSnapshot = null;
            // JSON snapshots create new objects even for unchanged files/spools.
            // Preserve their identities so KO does not destroy/rebind whole lists
            // on every tune/temperature update, including hidden Settings tables.
            value = reconcileSnapshot(self.state(), value);
            var oldPrompt = self.state().prompt || {};
            self.state(value);
            if (value.tune) {
                var active = $(document.activeElement);
                if (!active.is('[data-rme-tune="speed"]') && value.tune.speed !== undefined) self.tuneSpeed(value.tune.speed);
                if (!active.is('[data-rme-tune="fan"]') && self.tuneFanPercent() !== null) self.tuneFan(self.tuneFanPercent());
                self.printBrightnessRows.forEach(function (row) {
                    var actual = value.tune[row.kind + "_print"];
                    if (!active.is('[data-rme-brightness="' + row.kind + '"]') && actual !== undefined && Number(actual) >= 0) row.draft(Number(actual));
                });
                var count = Math.min(8, Number((value.machine || {}).tool_capacity) || 0);
                if (self.tuneFlows().length !== count) {
                    self.tuneFlows(Array.from({length: count}, function (_, tool) {
                        return {tool: tool, label: "Tool " + (tool + 1), draft: ko.observable(100), actual: ko.observable(100)};
                    }));
                }
                self.tuneFlows().forEach(function (row) {
                    var actual = value.tune["F" + row.tool];
                    if (actual !== undefined) {
                        row.actual(actual);
                        if (!active.is('[data-rme-flow="' + row.tool + '"]')) row.draft(actual);
                    }
                });
            }
            var reportedLightHold = Number((((value.light || {}).live || {}).hold));
            if (reportedLightHold > 0 && self.chamberLightLatchPending()) {
                self.chamberLightLatchPending(false);
                if (self.chamberLightLatchPendingTimer) window.clearTimeout(self.chamberLightLatchPendingTimer);
                self.chamberLightLatchPendingTimer = null;
            }
            if (!value.connected) {
                self.chamberLightLastPressAt = 0;
                self.chamberLightTemporary(false);
                self.chamberLightLatchPending(false);
                if (self.chamberLightLatchPendingTimer) window.clearTimeout(self.chamberLightLatchPendingTimer);
                self.chamberLightLatchPendingTimer = null;
                self.clearChamberLightRefreshTimers();
            }
            var storageSupported = !!(value.supported && value.storage && value.storage.supported);
            var nativeFiles = (value.storage && value.storage.native_files) || [];
            var nativeKey = (storageSupported ? "rme|" : "native|") + nativeFiles.map(function (item) {
                return [item.path, item.size, item.category].join(":");
            }).join("|");
            if (self.fileManagerBridgeInstalled && nativeKey !== self.nativeFilesKey) {
                self.nativeFilesKey = nativeKey;
                self.files.requestData();
            }
            var download = value.storage && value.storage.download;
            var ownsDownload = download && download.request_id === self.downloadClientId;
            if (ownsDownload && download.id && self.activeDownloadJobId === "pending") {
                self.activeDownloadJobId = download.id;
            }
            if (download && download.id && self.activeDownloadJobId === download.id) {
                var progressDialog = ensureDownloadProgressDialog();
                progressDialog.find(".bar").css("width", Math.max(0, Math.min(100, Number(download.progress) || 0)) + "%");
                progressDialog.find(".rme-download-progress-text").text(self.storageDownloadSummary());
                progressDialog.find(".progress").toggleClass("active", ["queued", "downloading"].indexOf(download.status) >= 0);
                progressDialog.find(".rme-download-progress-close").toggle(download.status === "ready" || download.status === "error");
            }
            if (ownsDownload && download.id && download.status === "ready" && !self.handledDownloadJobs[download.id]) {
                self.handledDownloadJobs[download.id] = true;
                if (download.target === "device") {
                    var link = document.createElement("a");
                    link.href = OctoPrint.getBlueprintUrl("rme_compatibility") +
                        "storage/downloads/" + encodeURIComponent(download.id);
                    link.download = download.name || "download.bin";
                    link.style.display = "none";
                    document.body.appendChild(link);
                    link.click();
                    document.body.removeChild(link);
                    new PNotify({title: "Printer file ready", text: download.name + " was copied through the Pi and sent to this device.", type: "success"});
                } else {
                    new PNotify({title: "Printer file stored on Pi", text: download.name, type: "success"});
                }
            }
            var prompt = value.prompt || {};
            if (prompt.kind === "preflight") {
                if (prompt.actions && prompt.actions.length && (oldPrompt.kind !== "preflight" ||
                        oldPrompt.preflight_id !== prompt.preflight_id || oldPrompt.stage !== prompt.stage)) {
                    self.showPreflight();
                }
            } else if (oldPrompt.kind === "preflight") {
                $("#rme-print-check").modal("hide");
            }
            self.updateToolmapNotice(prompt);
            self.updateFirmwareRecoveryNotice(value.workflow, prompt);
            // Jobs normally have the same tool count. Do not carry disabled or
            // mismatched drafts from an earlier review into a new print.
            function reviewIdentity(p) { return p.job_id || p.review_id || p.updated; }
            if (prompt.kind === "toolmap" && (oldPrompt.kind !== "toolmap" ||
                    reviewIdentity(oldPrompt) !== reviewIdentity(prompt) || self.mappingRows().length !== Number(prompt.count))) {
                var count = Number(prompt.count || 0);
                var options = [];
                var rows = [];
                for (var index = 0; index < count; index++) options.push(index);
                for (var logical = 0; logical < count; logical++) {
                    var initial = prompt.mapping && prompt.mapping[logical] !== undefined ? prompt.mapping[logical] : logical;
                    rows.push({logical: logical, physical: ko.observable(Number(initial))});
                }
                self.physicalTools(options);
                self.mappingRows(rows);
                self.mappingEnabled(prompt.enabled !== false);
                self.mappingExpanded(!prompt.skip_mapping);
                self.fallbackSelections({});
            }
            if (value.theme) {
                ko.utils.arrayForEach(self.themeKeys, function (entry) {
                    if (value.theme[entry.key] !== undefined) {
                        var color = toHexColor(value.theme[entry.key]);
                        if (entry.value() !== color) entry.value(color);
                    }
                });
            }
            if (value.lock && value.lock.enabled !== undefined) {
                var lockEnabled = !!Number(value.lock.enabled);
                if (self.lockEnabled() !== lockEnabled) self.lockEnabled(lockEnabled);
            }
            if (value.light) {
                var screen = Number(value.light.screen_print);
                var chamber = Number(value.light.chamber_print);
                var status = Number(value.light.status_print);
                if (screen >= 0 && self.lightScreen() !== screen) self.lightScreen(screen);
                if (chamber >= 0 && self.lightChamber() !== chamber) self.lightChamber(chamber);
                if (status >= 0 && self.lightStatus() !== status) self.lightStatus(status);
                if (Number(value.light.schema) >= 2) {
                    var snapshotKey = [value.light.screen, value.light.chamber, value.light.status,
                        value.light.screen_supported, value.light.chamber_supported,
                        value.light.status_supported].join(":");
                    if (snapshotKey !== self.lightSnapshotKey) {
                        self.lightSnapshotKey = snapshotKey;
                        var packed = {
                            screen: Number(value.light.screen) || 0,
                            chamber: Number(value.light.chamber) || 0,
                            status: Number(value.light.status) || 0
                        };
                        ko.utils.arrayForEach(self.persistentLightProfiles, function (profile) {
                            var supported = !!Number(value.light[profile.key + "_supported"]);
                            profile.supported(supported);
                            if (!applyDecodedBrightness(profile, value.light.states, profile.key)) {
                                applyPackedBrightness(profile, packed[profile.key]);
                            }
                        });
                    }
                }
            }
            var pending = value.spoolmanager && value.spoolmanager.pending_new;
            var pendingKey = pending ? [pending.tool, pending.material, pending.color].join(":") : "";
            if (pending && pendingKey !== self.pendingSpoolKey) {
                self.pendingSpoolKey = pendingKey;
                self.newSpoolName(pending.display_name || "New spool");
                self.newSpoolVendor(pending.vendor || "");
                self.newSpoolMaterial(pending.material || "PLA");
                self.newSpoolColor(pending.color || "#808080");
                self.newSpoolColorName(pending.color_name || "");
                self.newSpoolWeight(pending.total_weight || 1000);
                self.newSpoolNozzle(pending.nozzle_temperature || 215);
                self.newSpoolBed(pending.bed_temperature || 60);
            } else if (!pending) {
                self.pendingSpoolKey = "";
            }
            var machineTools = Number((value.machine || {}).logical_tools || 0);
            var selectedByTool = {};
            var loadedByTool = {};
            ko.utils.arrayForEach((value.spoolmanager || {}).selected || [], function (item) {
                var tool = Number(item.tool);
                selectedByTool[tool] = Number(item.database_id);
                machineTools = Math.max(machineTools, tool + 1);
            });
            ko.utils.arrayForEach(value.loaded_filaments || [], function (item) {
                var tool = Number(item.tool);
                loadedByTool[tool] = item;
                machineTools = Math.max(machineTools, tool + 1);
            });
            var selectionKey = [machineTools].concat(Object.keys(selectedByTool).sort().map(function (tool) {
                return tool + ":" + selectedByTool[tool];
            })).concat(Object.keys(loadedByTool).sort().map(function (tool) {
                var item = loadedByTool[tool];
                return tool + ":" + [item.firmware_profile, item.firmware_material, item.material, item.color, item.vendor].join(":");
            })).join("|");
            if (selectionKey !== self.spoolSelectionKey) {
                self.spoolSelectionKey = selectionKey;
                var drafts = {};
                ko.utils.arrayForEach(self.spoolSelectionRows(), function (row) {
                    if (row.dirty()) drafts[row.tool] = normalizeDatabaseId(row.selected());
                });
                var selectionRows = [];
                for (var tool = 0; tool < machineTools; tool++) {
                    var selectionRow = makeSpoolSelectionRow(
                        tool,
                        loadedByTool[tool] || null,
                        selectedByTool[tool] === undefined ? null : selectedByTool[tool]
                    );
                    if (Object.prototype.hasOwnProperty.call(drafts, tool)) {
                        selectionRow.selected(drafts[tool]);
                        self.changeSpoolSelection(selectionRow);
                    }
                    selectionRows.push(selectionRow);
                }
                self.spoolSelectionRows(selectionRows);
            }
            if (self.allViewModelsBound) installSpoolManagerPanel();
            scheduleCoreWorkflowRender();
        };
        self.discover = function () { self.command("discover"); };
        self.openSession = function () { self.command("open_session"); };
        self.respond = function (action) { self.command("respond", {action: action}); };
        self.selectIndxSlot = function (entry) { self.command("select_indx_slot", {slot: entry.slot}); };
        self.resetToolmap = function () { self.command("reset_toolmap"); };
        self.showToolMapping = function () {
            if (!self.hasToolmapPrompt()) return;
            $("#rme-tool-mapping").modal("show");
        };
        self.applyToolmap = function () {
            if (!self.canApplyToolmap()) return;
            var mapping = {};
            var used = {};
            var duplicate = false;
            ko.utils.arrayForEach(self.mappingRows(), function (row) {
                var physical = Number(row.physical());
                duplicate = duplicate || used[physical] === true;
                used[physical] = true;
                mapping[row.logical] = physical;
            });
            if (duplicate) {
                new PNotify({title: "Invalid tool mapping", text: "Each physical tool can only be selected once.", type: "error"});
                return;
            }
            self.command("apply_toolmap", {mapping: mapping, enabled: self.mappingEnabled(), fallbacks: self.fallbackSelections(), review_id: self.prompt().review_id});
        };
        self.touchToolmap = function () {
            if (self.hasToolmapPrompt() && !self.prompt().timer_paused) self.command("touch_toolmap");
            return true;
        };
        self.chooseUpload = function (_, event) { self.pendingUpload(event.target.files[0] || null); };
        self.uploadToPi = function () {
            var file = self.pendingUpload();
            if (!file) return;
            // Use OctoPrint's client so browser sessions and API-key sessions
            // both receive the required CSRF/authentication headers. This path
            // must be relative because the client prepends BASEURL itself;
            // PLUGIN_BASEURL would create //plugin at root installations.
            self.piUploadProgress(0);
            self.piUploadActive(true);
            OctoPrint.postForm(
                "plugin/rme_compatibility/firmware",
                {file: file},
                {xhr: function () {
                    var request = $.ajaxSettings.xhr();
                    if (request.upload) {
                        request.upload.addEventListener("progress", function (event) {
                            if (event.lengthComputable) {
                                self.piUploadProgress(event.total ? event.loaded * 100 / event.total : 0);
                            }
                        });
                    }
                    return request;
                }}
            ).done(function (response) {
                self.piUploadProgress(100);
                self.piUploadActive(false);
                self.pendingUpload(null);
                self.selectedFirmware(response.file.name);
                self.acceptState(response.state);
                new PNotify({title: "Firmware stored on Pi", text: response.file.name, type: "success"});
            }).fail(function (xhr) {
                self.piUploadActive(false);
                new PNotify({title: "Firmware upload failed", text: responseError(xhr), type: "error", hide: false});
            });
        };
        self.stageFirmware = function () { self.command("stage_firmware", {filename: self.selectedFirmware()}); };
        self.stageAndFlashFirmware = function () {
            if (window.confirm("Stage, verify, and flash this firmware in one operation? The printer will reboot only after the transfer is verified.")) {
                self.command("stage_and_flash_firmware", {filename: self.selectedFirmware()});
            }
        };
        self.stageOctoprintFirmware = function (flashAfterStage) {
            var entry = self.octoprintFirmwareEntry();
            if (!entry || !entry.path) return;
            var command = flashAfterStage ?
                "stage_and_flash_octoprint_firmware" : "stage_octoprint_firmware";
            ensureOctoprintFirmwareDialog().modal("hide");
            self.command(command, {path: entry.path});
        };
        self.cancelFirmware = function () { self.command("cancel_firmware"); };
        self.recoverTransfer = function () {
            if (window.confirm("Stop RME transfers and disconnect? The uploaded source is kept. Power-cycle the printer before reconnecting or confirming recovery.")) {
                self.command("recover_transfer");
            }
        };
        self.showRmeSection = function (section) {
            $("#settings_dialog").modal("hide");
            self.showRmeTab();
            if (section === "storage") self.settingsStorageExpanded(true);
            var target = document.getElementById("rme-tab-" + section);
            if (target && target.scrollIntoView) target.scrollIntoView({block: "start"});
        };
        self.showLiveControls = function () {
            $("#settings_dialog").modal("hide");
            $("a[href='#control']").tab("show");
        };
        self.unstageFirmware = function () {
            if (window.confirm("Remove the staged firmware from the printer? The BBF stored on this Pi will be kept.")) {
                self.command("unstage_firmware");
            }
        };
        self.refreshFirmwareStatus = function () {
            self.command("refresh_firmware_status");
        };
        self.confirmPrinterReboot = function () {
            if (window.confirm("Confirm that the printer itself was power-cycled or rebooted? RME communication will be unlocked.")) {
                self.command("confirm_printer_reboot");
            }
        };
        self.resumePartialTransfer = function () {
            self.command("partial_resume");
        };
        self.deferPartialTransfer = function () {
            self.command("partial_defer");
        };
        self.discardPartialTransfer = function () {
            if (window.confirm("Discard this interrupted upload and remove its private partial data from the printer?")) {
                self.command("partial_discard");
            }
        };
        self.cleanupNamedPartial = function () {
            var path = String(self.partialCleanupPath() || "").trim();
            if (!path || !window.confirm("Probe and remove only " + path + ".rme-part and " + path + ".rme-meta?")) return;
            self.command("partial_cleanup", {path: path});
        };
        self.deleteFirmware = function () {
            var filename = self.selectedFirmware();
            if (!filename || !window.confirm("Delete " + filename + " from this Pi?")) return;
            self.command("delete_firmware", {filename: filename}).done(function () {
                self.selectedFirmware(null);
            });
        };
        self.deleteAllFirmwareCopies = function () {
            var filenames = self.firmwareFiles().map(function (file) { return file.name; });
            if (!filenames.length || !window.confirm("Delete all " + filenames.length +
                " firmware BBF copies from this Pi? Printer firmware and the printer's staged image are not changed.\n\n" +
                filenames.join("\n"))) return;
            self.command("delete_firmware_copies", {filenames: filenames}).done(function () {
                self.selectedFirmware(null);
            });
        };
        self.flashFirmware = function () {
            if (window.confirm("Flash the verified firmware now? The printer will reboot and the bootloader will validate its signature and machine compatibility.")) {
                self.command("flash_firmware");
            }
        };
        self.applyMachineProfile = function () { self.command("apply_machine_profile"); };
        self.queryControls = function () { self.command("query_controls"); };
        self.clearChamberLightRefreshTimers = function () {
            ko.utils.arrayForEach(self.chamberLightRefreshTimers, function (timer) {
                window.clearTimeout(timer);
            });
            self.chamberLightRefreshTimers = [];
        };
        self.scheduleChamberLightRefresh = function () {
            self.clearChamberLightRefreshTimers();
            var policy = (self.state().light || {}).policy || {};
            var activitySeconds = Math.max(1, Number(policy.activity_timeout_s) || 30);
            var offSeconds = Math.max(0, Number(policy.off_timeout_s) || 0);
            var delays = [activitySeconds * 1000 + 500];
            if (offSeconds > 0) delays.push((activitySeconds + offSeconds) * 1000 + 1000);
            ko.utils.arrayForEach(delays, function (delay, index) {
                self.chamberLightRefreshTimers.push(window.setTimeout(function () {
                    if (index === 0) self.chamberLightTemporary(false);
                    self.command("query_chamber_light");
                }, delay));
            });
        };
        self.pressChamberLightButton = function () {
            var now = Date.now();
            if (self.chamberLightDisabled()) return;
            if (self.tuneAvailable()) {
                self.requestChamberLight(self.tuneLight() > 0 ? 0 : 1);
                return;
            }
            if (self.chamberLightHeld()) {
                self.chamberLightLastPressAt = 0;
                self.chamberLightTemporary(false);
                self.chamberLightLatchPending(false);
                if (self.chamberLightLatchPendingTimer) window.clearTimeout(self.chamberLightLatchPendingTimer);
                self.chamberLightLatchPendingTimer = null;
                self.clearChamberLightRefreshTimers();
                self.command("set_chamber_light_mode", {mode: "off"});
                return;
            }
            if (self.chamberLightLastPressAt && now - self.chamberLightLastPressAt < 2000) {
                self.chamberLightLastPressAt = 0;
                self.clearChamberLightRefreshTimers();
                self.chamberLightTemporary(false);
                self.chamberLightLatchPending(true);
                if (self.chamberLightLatchPendingTimer) window.clearTimeout(self.chamberLightLatchPendingTimer);
                self.chamberLightLatchPendingTimer = window.setTimeout(function () {
                    self.chamberLightLatchPending(false);
                    self.chamberLightLatchPendingTimer = null;
                    self.command("query_chamber_light");
                }, 4000);
                self.command("set_chamber_light_mode", {mode: "latched"});
                return;
            }
            if (self.chamberLightOn()) {
                self.chamberLightLastPressAt = 0;
                self.chamberLightTemporary(false);
                self.clearChamberLightRefreshTimers();
                self.command("set_chamber_light_mode", {mode: "off"});
                return;
            }
            self.chamberLightLastPressAt = now;
            self.chamberLightTemporary(true);
            self.command("set_chamber_light_mode", {mode: "temporary"});
            self.scheduleChamberLightRefresh();
        };
        self.uiControl = function (action, value) { self.command("ui_control", {action: action, value: value}); };
        self.lockNow = function () { self.command("lock_now"); };
        self.unlock = function () { self.command("lock_unlock", {pin: self.unlockPin()}); };
        self.applyLights = function () {
            self.command("set_temp_lights", {
                screen: Number(self.lightScreen()), chamber: Number(self.lightChamber()), status: Number(self.lightStatus())
            });
        };
        self.applyPersistentLights = function () {
            var values = {};
            ko.utils.arrayForEach(self.persistentLightProfiles, function (profile) {
                values[profile.key] = packBrightness(profile);
            });
            self.command("set_persistent_lights", values);
        };
        self.applyLockSettings = function () {
            self.command("set_lock", {
                pin: self.lockPinConfig(), timeout: Number(self.lockTimeout()),
                serial: self.lockSerial(), enabled: self.lockEnabled()
            });
        };
        self.applyTheme = function () {
            var colors = {};
            ko.utils.arrayForEach(self.themeKeys, function (entry) { colors[entry.key] = entry.value(); });
            self.command("set_theme", {colors: colors});
        };
        self.selectThemePreset = function (preset) {
            ko.utils.arrayForEach(self.themeKeys, function (entry) {
                entry.value(preset.colors[entry.key]);
            });
        };
        self.syncSpoolmanager = function () { self.command("sync_filaments_to_printer"); };
        self.syncFilamentsFromPrinter = function () { self.command("sync_filaments_from_printer"); };
        self.syncFilamentsToPrinter = function () { self.command("sync_filaments_to_printer"); };
        self.confirmProviderSync = function () { self.command("confirm_provider_sync"); };
        self.cancelProviderSync = function () { self.command("cancel_provider_sync"); };
        self.changeSpoolSelection = function (row) {
            row.dirty(normalizeDatabaseId(row.selected()) !== row.original);
        };
        self.applySpoolSelections = function () {
            var changed = self.spoolSelectionRows().filter(function (row) {
                return row.dirty();
            });
            if (!changed.length) {
                if (self.pendingProviderSync()) self.confirmProviderSync();
                return;
            }
            self.command("apply_spool_selections", {
                selections: changed.map(function (row) {
                    return {tool: row.tool, database_id: normalizeDatabaseId(row.selected())};
                })
            }).done(function () {
                ko.utils.arrayForEach(changed, function (row) {
                    row.original = normalizeDatabaseId(row.selected());
                    row.dirty(false);
                });
            });
        };
        self.showSpoolManagerTab = function () {
            // This action is commonly invoked from RME Compatibility Settings.
            // Dismiss that modal before activating SpoolManager's native page.
            $("#settings_dialog").modal("hide");
            $("a[href='#tab_plugin_SpoolManager']").tab("show");
            installSpoolManagerPanel();
        };
        self.showFilamentMapping = function () {
            $("#rme-tool-mapping").modal("hide");
            // SpoolManager can be edited without passing through this plugin,
            // so each mapping session must start with a fresh full inventory.
            self.command("refresh_spool_inventory").always(function () {
                $("#settings_dialog").modal("hide");
                self.showRmeTab();
                var panel = ensureRmeSpoolMappingPanel();
                panel.show();
                if (panel.length) {
                    panel[0].focus();
                    if (panel[0].scrollIntoView) panel[0].scrollIntoView({block: "nearest"});
                }
            });
        };
        self.createSpoolInSpoolManager = function (row) {
            var tab = document.getElementById("tab_spoolOverview");
            var spoolManager = tab && ko.dataFor(tab);
            if (!spoolManager || typeof spoolManager.addNewSpool !== "function" || !spoolManager.spoolDialog) {
                new PNotify({
                    title: "SpoolManager is not ready",
                    text: "Open the Spools tab and try again after its inventory finishes loading.",
                    type: "error"
                });
                return;
            }
            if (spoolManager.spoolDialog.rmeRestoreNewSpool) spoolManager.spoolDialog.rmeRestoreNewSpool();
            self.showSpoolManagerTab();
            spoolManager.addNewSpool();
            var item = spoolManager.spoolDialog.spoolItemForEditing;
            if (!item) return;
            var values = spoolDefaultsForTool(row);
            setSpoolManagerField(item, "displayName", values.displayName);
            setSpoolManagerField(item, "vendor", values.vendor);
            setSpoolManagerField(item, "material", values.material);
            setSpoolManagerField(item, "temperature", values.nozzle);
            setSpoolManagerField(item, "bedTemperature", values.bed);
            setSpoolManagerField(item, "color", values.color);
            setSpoolManagerField(item, "colorName", values.colorName);
            setSpoolManagerField(item, "totalWeight", values.weight);
            setSpoolManagerField(item, "totalCombinedWeight", values.weight);
            setSpoolManagerField(item, "usedWeight", 0);
            setSpoolManagerField(item, "selectedForTool", row.tool);
            // Native Save only persists the record; selectedForTool is merely
            // the separate "select for printing" dropdown. Save through RME
            // to obtain the exact created ID, retaining all native fields.
            var dialog = spoolManager.spoolDialog;
            var api = dialog.apiClient;
            if (!api || typeof api.callSaveSpool !== "function") return;
            var originalSave = api.callSaveSpool;
            var pending = false;
            var createdId = null;
            var modal = $(dialog.spoolDialog);
            function restoreSave() {
                if (api.callSaveSpool === saveForSlot) api.callSaveSpool = originalSave;
                if (dialog.rmeRestoreNewSpool === restoreSave) dialog.rmeRestoreNewSpool = null;
                modal.off("hidden.rmeNewSpool", restoreSave);
            }
            function saveForSlot(edited, callback) {
                if (edited !== item) return originalSave.apply(this, arguments);
                if (pending) return;
                pending = true;
                function assignCreated() {
                    self.command("select_spool", {tool: Number(row.tool), database_id: createdId})
                        .done(function () {
                            restoreSave();
                            self.command("refresh_spool_inventory");
                            callback(); // Preserve native table/sidebar reload and dialog close.
                        }).always(function () { pending = false; });
                }
                if (createdId !== null) {
                    assignCreated(); // Assignment retry must not create another spool.
                    return;
                }
                self.command("create_native_spool", {tool: Number(row.tool), spool: ko.toJS(edited)})
                    .done(function (result) {
                        createdId = result.created_spool.database_id;
                        setSpoolManagerField(item, "databaseId", createdId);
                        assignCreated();
                    }).fail(function () { pending = false; });
            }
            api.callSaveSpool = saveForSlot;
            dialog.rmeRestoreNewSpool = restoreSave;
            modal.on("hidden.rmeNewSpool", restoreSave);
        };
        self.createSpoolForMappingRow = function (row) {
            if (self.spoolManagerProvider()) {
                self.createSpoolInSpoolManager(row);
                return;
            }
            var values = spoolDefaultsForTool(row);
            self.newSpoolTool(Number(row.tool));
            self.command("begin_new_spool", {tool: Number(row.tool)}).done(function () {
                self.newSpoolName(values.displayName);
                self.newSpoolVendor(values.vendor);
                self.newSpoolMaterial(values.material);
                self.newSpoolColor(values.color);
                self.newSpoolColorName(values.colorName);
                self.newSpoolWeight(values.weight);
                self.newSpoolNozzle(values.nozzle);
                self.newSpoolBed(values.bed);
                self.showRmeTab();
            });
        };
        self.beginNewSpool = function () {
            self.command("begin_new_spool", {tool: Number(self.newSpoolTool())});
        };
        self.activatePendingSpool = function (item) {
            self.command("activate_pending_spool", {tool: Number(item.tool)});
        };
        self.createSpool = function () {
            self.command("create_spool", {
                display_name: self.newSpoolName(), vendor: self.newSpoolVendor(),
                material: self.newSpoolMaterial(), color: self.newSpoolColor(),
                color_name: self.newSpoolColorName(), total_weight: Number(self.newSpoolWeight()),
                nozzle_temperature: Number(self.newSpoolNozzle()), bed_temperature: Number(self.newSpoolBed())
            });
        };
        self.cancelNewSpool = function () { self.command("cancel_new_spool"); };
        self.refreshStorage = function () {
            self.command("storage_list", {path: self.storage().path || "/"});
        };
        self.storageParent = function () {
            var parts = String(self.storage().path || "/").split("/").filter(Boolean);
            parts.pop();
            self.command("storage_list", {path: "/" + parts.join("/")});
        };
        self.storageOpen = function (entry) {
            if (entry.type === "dir" && !self.storageBatchBusy()) self.command("storage_list", {path: entry.path});
        };
        self.startStorageDownload = function (entry, target) {
            if (!entry || !entry.path) return;
            self.activeDownloadJobId = "pending";
            var dialog = ensureDownloadProgressDialog();
            dialog.find(".bar").css("width", "0%");
            dialog.find(".progress").addClass("active");
            dialog.find(".rme-download-progress-text").text("Waiting for the printer transfer queue…");
            dialog.find(".rme-download-progress-close").hide();
            dialog.modal("show");
            self.command("storage_download", {path: entry.path, target: target, request_id: self.downloadClientId}).fail(function (xhr) {
                self.activeDownloadJobId = null;
                dialog.find(".progress").removeClass("active");
                dialog.find(".rme-download-progress-text").text(responseError(xhr));
                dialog.find(".rme-download-progress-close").show();
            });
        };
        self.storageDownloadToPi = function (entry) {
            self.startStorageDownload(entry, "pi");
        };
        self.storageDownloadToDevice = function (entry) {
            self.startStorageDownload(entry, "device");
        };
        self.storageDownload = function (entry) {
            self.downloadChoiceEntry(entry);
            ensureDownloadChoiceDialog().find(".rme-download-name").text(entry.name || entry.path);
            ensureDownloadChoiceDialog().modal("show");
        };
        self.downloadCachedStorageFile = function (entry) {
            if (!entry || !entry.id) return;
            var link = document.createElement("a");
            link.href = OctoPrint.getBlueprintUrl("rme_compatibility") +
                "storage/downloads/" + encodeURIComponent(entry.id);
            link.download = entry.name || "download.bin";
            link.style.display = "none";
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
        };
        self.deleteCachedStorageFile = function (entry) {
            if (!entry || !entry.id || !window.confirm("Delete " + entry.name +
                " from this Pi? The printer USB copy will not be changed.")) return;
            self.command("storage_download_delete", {id: entry.id});
        };
        self.storageDelete = function (entry) {
            self.deleteStorageEntries([entry]);
        };
        self.deleteStorageEntries = function (entries) {
            if (!entries.length || self.storageBatchBusy()) return;
            var recursive = entries.some(function (entry) { return entry.type === "dir"; });
            var warning = "Delete " + entries.length + " selected USB " + (entries.length === 1 ? "entry" : "entries") + "?\n\n" +
                entries.map(function (entry) { return entry.path; }).join("\n") +
                (recursive ? "\n\nALL CONTENTS of selected folders will also be deleted." : "") + "\nThis cannot be undone.";
            if (!window.confirm(warning)) return;
            self.storageBatchBusy(true);
            self.command("storage_delete_many", {paths: entries.map(function (entry) { return entry.path; }), recursive: recursive})
                .done(function () { self.storageSelectedPaths([]); })
                .always(function () { self.storageBatchBusy(false); });
        };
        self.storageDeleteSelected = function () {
            self.deleteStorageEntries(self.storageSelectedEntries());
        };
        self.storageMoveSelected = function () {
            var entries = self.storageSelectedEntries().slice();
            if (!entries.length || self.storageBatchBusy()) return;
            var directory = window.prompt("Move selected entries into existing USB folder", self.storage().path || "/");
            if (directory === null) return;
            directory = "/" + directory.split("/").filter(Boolean).join("/");
            if (!window.confirm("Move " + entries.length + " entries into " + directory + "? Existing names will not be replaced.")) return;
            self.storageBatchBusy(true);
            var index = 0;
            function next() {
                if (index >= entries.length) {
                    self.storageSelectedPaths([]);
                    self.storageBatchBusy(false);
                    return;
                }
                var entry = entries[index++];
                var destination = directory.replace(/\/$/, "") + "/" + entry.name;
                if (destination === entry.path) { next(); return; }
                self.command("storage_rename", {path: entry.path, destination: destination})
                    .done(next).fail(function () { self.storageBatchBusy(false); });
            }
            next();
        };
        self.storageRename = function (entry) {
            var name = window.prompt("New name", entry.name);
            if (!name || name === entry.name) return;
            var parent = String(entry.path).split("/").slice(0, -1).join("/") || "/";
            self.command("storage_rename", {
                path: entry.path, destination: parent.replace(/\/$/, "") + "/" + name
            });
        };
        self.storageMove = function (entry) {
            var destination = window.prompt("New full printer path", entry.path);
            if (!destination || destination === entry.path) return;
            if (destination.charAt(0) !== "/") destination = "/" + destination;
            self.command("storage_rename", {
                path: entry.path, destination: destination
            });
        };
        self.storageMkdir = function () {
            var name = window.prompt("New folder name");
            if (!name) return;
            self.command("storage_mkdir", {
                path: String(self.storage().path || "/").replace(/\/$/, "") + "/" + name
            });
        };
        self.storagePrint = function (entry) {
            if (window.confirm("Start printing " + entry.name + " from printer USB?")) {
                self.command("storage_print", {path: entry.path});
            }
        };
        self.storageFlash = function (entry) {
            if (window.confirm("Queue " + entry.name + " for bootloader flashing? The printer will reboot.")) {
                self.command("storage_flash", {path: entry.path});
            }
        };
        self.chooseStorageUpload = function (_, event) {
            self.pendingStorageUpload(event.target.files[0] || null);
        };
        self.uploadStorage = function () {
            var file = self.pendingStorageUpload();
            if (!file) return;
            self.storageUploadProgress(0);
            self.storageUploadActive(true);
            OctoPrint.postForm(
                "plugin/rme_compatibility/storage/upload",
                {file: file, path: self.storage().path || "/"},
                {xhr: function () {
                    var request = $.ajaxSettings.xhr();
                    if (request.upload) {
                        request.upload.addEventListener("progress", function (event) {
                            if (event.lengthComputable) {
                                self.storageUploadProgress(event.total ? event.loaded * 100 / event.total : 0);
                            }
                        });
                    }
                    return request;
                }}
            ).done(function (response) {
                self.storageUploadProgress(100);
                self.storageUploadActive(false);
                self.pendingStorageUpload(null);
                self.acceptState(response);
                new PNotify({title: "Uploaded to printer USB", text: file.name, type: "success"});
            }).fail(function (xhr) {
                self.storageUploadActive(false);
                new PNotify({title: "Printer USB upload failed", text: responseError(xhr), type: "error", hide: false});
            });
        };
        self.storageFileSize = function (entry) { return entry.type === "dir" ? "Folder" : formatBytes(entry.size); };
        self.storageCanPrint = function (entry) { return entry.type === "file" && /\.(?:gcode|gco|bgcode)$/i.test(entry.name); };
        self.storageCanFlash = function (entry) { return entry.type === "file" && /\.bbf$/i.test(entry.name); };
        self.showRmeTab = function () {
            $("a[href='#tab_plugin_rme_compatibility']").tab("show");
        };

        self.onBeforeBinding = function () {
            installFileManagerBridge();
            OctoPrint.simpleApiGet("rme_compatibility").done(self.acceptState);
            window.setInterval(function () {
                self.tick(Date.now());
                updateCorePrintClock();
                updateSelectedPreview();
                scheduleCoreWorkflowRender();
            }, 1000);
        };
        self.onServerReconnect = function () {
            // A pending prompt may be unchanged while this browser was away.
            // Fetch the authoritative state and allow it to open again once.
            self.toolmapNoticeKey = "";
            OctoPrint.simpleApiGet("rme_compatibility").done(self.acceptState);
        };
        self.integrateCancelObjectPreview = function () {
            var list = $("#tab_plugin_cancelobject #cancel-table");
            var preview = $("#rme-object-overview");
            if (!list.length || !preview.length) return;
            // Both plugins have bound their own roots already. Moving the node
            // retains RME's context without rebinding Cancel Object's controls.
            preview.detach().insertBefore(list);
            preview.find(".rme-object-list").hide();
            var native = ko.dataFor(list[0]);
            if (native && typeof native.cancelObject === "function" && !native._rmeCompletedGuard) {
                native._rmeCompletedGuard = true;
                var cancel = native.cancelObject, update = native.updateObjectList;
                native.cancelObject = function (id) {
                    if (!self.state().supported) return cancel.apply(this, arguments);
                    var rows = self.objectList().filter(function (row) { return String(row.id) === String(id); });
                    if (rows.length === 1) self.cancelOverviewObject(rows[0], true);
                    else self.objectStatus("Object boundaries are unavailable; refresh objects first.");
                };
                if (typeof update === "function") native.updateObjectList = function () {
                    var result = update.apply(this, arguments);
                    self.syncNativeObjectButtons();
                    return result;
                };
            }
            self.syncNativeObjectButtons();
            $("a[href='#tab_plugin_rme_compatibility_objects']").closest("li").hide();
        };
        self.onAllBound = function () {
            self.installPauseConfirmation();
            self.installContinuousPrintMaterialWarning();
            // Keep the bound editor outside tab overflow/transform containers.
            $("#rme-tool-mapping").detach().appendTo(document.body);
            $("#rme-print-check").detach().appendTo(document.body);
            self.installDashboardHeight();
            self.installDashboardWidgets();
            self.renderDashboardSensors();
            self.renderToolChangeWidget();
            self.integrateCancelObjectPreview();
            // Move the already-bound controls once, preserving their KO context.
            if ($("#control").length) $("#rme-print-controls").detach().appendTo("#control");
            self.allViewModelsBound = true;
            // The initial API reply can arrive before the modal is bound/moved.
            self.toolmapNoticeKey = "";
            self.updateToolmapNotice(self.prompt());
            installSpoolManagerPanel();
            installSpoolManagerSidebar();
            updateCorePrintClock();
            scheduleCoreWorkflowRender();
        };
        self.onSettingsShown = function () {
            // Use the live cached state. Opening OctoPrint Settings must not
            // trigger a full configuration refresh or recursive USB scan.
            // Explicit refresh buttons and the regular tune poll remain active.
        };
        self.onDataUpdaterPluginMessage = function (plugin, data) {
            if (plugin === "continuousprint" && data && data.type === "setstate") {
                try {
                    var cp = typeof data.state === "string" ? JSON.parse(data.state) : data.state;
                    if (cp && typeof cp === "object") self.showContinuousPrintMaterialWarning(cp.status, cp.statusType);
                } catch (error) { /* Leave existing warnings intact for malformed provider messages. */ }
            }
            if (plugin === "rme_compatibility" && data.retry_notice) {
                new PNotify({title: "RME reprint", text: data.retry_notice.message,
                    type: data.retry_notice.error ? "error" : "success"});
                return;
            }
            if (plugin === "rme_compatibility") {
                var incomingStamp = data && data._snapshot;
                var pendingStamp = self.pendingStateSnapshot && self.pendingStateSnapshot._snapshot;
                var currentStamp = self.state()._snapshot;
                if (incomingStamp && [pendingStamp, currentStamp].some(function (stamp) {
                    return stamp && stamp.epoch === incomingStamp.epoch && Number(stamp.revision) > Number(incomingStamp.revision);
                })) return;
                self.pendingStateSnapshot = data;
                if (!self.stateFrameScheduled) {
                    self.stateFrameScheduled = true;
                    (window.requestAnimationFrame || function (callback) { return window.setTimeout(callback, 16); })(function () {
                        self.stateFrameScheduled = false;
                        var latest = self.pendingStateSnapshot;
                        self.pendingStateSnapshot = null;
                        if (latest) self.acceptState(latest);
                    });
                }
            }
            if (plugin === "cancelobject" && Array.isArray(data.objects)) {
                self.cancelObjects(data.objects.filter(function (o) { return !o.ignore; }));
            }
            if (plugin === "cancelobject" && data.navBarActive) {
                $("#navbar_plugin_cancelobject .navbar-text").attr("title", "Current Object: " + data.navBarActive);
            }
        };

        function normalizeDatabaseId(value) {
            return value === null || value === undefined || value === "" ? null : Number(value);
        }

        function materialFamily(value) {
            var material = String(value || "").trim().toUpperCase();
            var aliases = {
                "PET": "PETG", "PLA+": "PLA", "PLA_PLUS": "PLA",
                "PLAPLUS": "PLA", "TPU": "FLEX", "TPE": "FLEX",
                "NYLON": "PA"
            };
            if (aliases[material]) return aliases[material];
            var families = ["PETG", "PLA", "ASA", "ABS", "PC", "PVB", "HIPS", "PP", "FLEX", "PA"];
            for (var index = 0; index < families.length; index++) {
                var family = families[index];
                if (material === family || material.indexOf(family + "-") === 0 || material.indexOf(family + "_") === 0) {
                    return family;
                }
            }
            return material;
        }

        function mappingMaterial(value) {
            var name = String(value || "").trim().toUpperCase();
            if (["", "---", "NONE", "UNKNOWN", "NEW"].indexOf(name) >= 0) return "";
            if (/^(?:[A-Z]{1,3}-0[0-9A-Z]{2}|S[0-9A-Z]{6})$/.test(name)) return "";
            return ({PET: "PETG", TPU: "FLEX", TPE: "FLEX", NYLON: "PA"})[name] || name;
        }

        function mappingLoadedMaterial(loaded) {
            loaded = loaded || {};
            var reported = loaded.firmware_reported_material || loaded.firmware_material;
            var profile = loaded.firmware_profile || loaded.profile;
            return mappingMaterial(reported && reported === profile && loaded.provider_material ?
                loaded.provider_material : (loaded.firmware_material || loaded.material));
        }

        self.chooseMappingSpool = function (row, spool) {
            row.selected(spool.database_id);
            self.changeSpoolSelection(row);
        };
        function makeSpoolSelectionRow(tool, loaded, selected) {
            var original = normalizeDatabaseId(selected);
            var row = {
                tool: tool,
                loaded: loaded,
                original: original,
                selected: ko.observable(original),
                dirty: ko.observable(false)
            };
            row.material = mappingLoadedMaterial(loaded);
            row.availableSpools = ko.pureComputed(function () {
                var inventory = self.inventorySpools().slice();
                if (!row.material) return [];
                var matching = inventory.filter(function (spool) {
                    return mappingMaterial(spool.material) === row.material;
                });
                return matching;
            });
            row.search = ko.observable("");
            row.choiceLimit = ko.observable(30);
            row.filteredSpools = ko.pureComputed(function () {
                var query = row.search().trim().toLowerCase();
                return row.availableSpools().filter(function (spool) {
                    return !query || [spool.display_name, spool.material, spool.vendor,
                        spool.color_name, spool.database_id].join(" ").toLowerCase().indexOf(query) >= 0;
                });
            });
            row.visibleSpools = ko.pureComputed(function () { return row.filteredSpools().slice(0, row.choiceLimit()); });
            row.moreSpools = ko.pureComputed(function () { return row.filteredSpools().length > row.choiceLimit(); });
            row.showMore = function () { row.choiceLimit(row.choiceLimit() + 30); };
            row.search.subscribe(function () { row.choiceLimit(30); });
            return row;
        }

        function spoolDefaultsForTool(row) {
            var loaded = row.loaded || {};
            var queued = ko.utils.arrayFirst(self.pendingNewSpools(), function (item) {
                return Number(item.tool) === Number(row.tool);
            }) || {};
            var material = mappingMaterial(queued.material) || mappingLoadedMaterial(loaded) || "PLA";
            if (material === "NEW" || material === "---") material = "PLA";
            var colorName = queued.color_name || loaded.color_name || "";
            if (colorName === "None" || colorName === "Custom") colorName = "";
            var displayName = queued.display_name || loaded.display_name ||
                [colorName, material].filter(Boolean).join(" ") || ("Printer tool T" + row.tool);
            var configuredWeight = self.settings.settings.plugins.rme_compatibility.spoolmanager_default_weight;
            configuredWeight = ko.unwrap(configuredWeight);
            return {
                displayName: displayName,
                vendor: (queued.vendor || loaded.manufacturer || loaded.vendor || "").replace(/^none$/i, ""),
                material: material,
                color: queued.color || loaded.color || "#808080",
                colorName: colorName || "Printer color",
                weight: Number(queued.total_weight || configuredWeight || 1000),
                nozzle: Number(queued.nozzle_temperature || loaded.nozzle_temperature || 215),
                bed: Number(queued.bed_temperature || loaded.bed_temperature || 60)
            };
        }

        function setSpoolManagerField(item, name, value) {
            if (item && typeof item[name] === "function") item[name](value);
        }

        function installSpoolManagerPanel() {
            if (!self.allViewModelsBound || self.spoolManagerPanelInstalled) return;
            var tab = $("#tab_spoolOverview");
            if (!tab.length) return;
            var panel = $(
                '<div id="rme-spoolmanager-mapping" class="well rme-spoolmanager-mapping" tabindex="0" role="region" aria-label="Printer loadout mapping" data-bind="visible: spoolManagerProvider">' +
                '<div class="rme-spoolmanager-heading"><div><h4>Printer loadout mapping <small>RME</small></h4>' +
                '<p>Use SpoolManager’s native selector for each loaded printer tool, or create a new spool with the known printer data prefilled.</p></div></div>' +
                '<table class="table table-condensed"><thead><tr><th>Tool</th><th>Loaded on printer</th><th>Current SpoolManager assignment</th><th>Actions</th></tr></thead>' +
                '<tbody data-bind="foreach: spoolSelectionRows"><tr data-bind="css: {\'rme-spool-mapping-dirty\': dirty}">' +
                '<td data-bind="text: \'T\' + tool"></td><td><span class="rme-color-dot" data-bind="visible: loaded, style: {backgroundColor: loaded && loaded.color}"></span> ' +
                '<span data-bind="text: $parent.loadedFilamentLabel(loaded)"></span></td>' +
                '<td class="rme-native-provider-selection" data-bind="text: $parent.mappingSelectionLabel($data)"></td>' +
                '<td class="rme-spool-mapping-actions"><button class="btn btn-mini" data-bind="click: $parent.openNativeSpoolSelector"><i class="fa fa-ellipsis-h"></i> Select spool…</button> ' +
                '<button class="btn btn-mini" data-bind="click: $parent.createSpoolInSpoolManager"><i class="fa fa-plus"></i> Create new…</button></td>' +
                '</tr></tbody></table><p class="help-block">Create new opens SpoolManager’s native spool editor with the printer’s known material, vendor, color, and temperatures prefilled.</p>' +
                '<div class="alert alert-warning" data-bind="visible: pendingProviderSync, text: pendingProviderSync() && pendingProviderSync().message"></div>' +
                '<div class="rme-mapping-actions"><button type="button" class="btn btn-primary" data-bind="click: syncFilamentsToPrinter, enable: canSyncFilaments">Apply filament mapping to printer</button>' +
                '<button type="button" class="btn" data-bind="click: syncFilamentsFromPrinter, enable: canSyncFilaments">Use printer filament mapping</button></div>' +
                '<p class="help-block">SpoolManager saves spool selections. Apply sends those selections to the printer; Use printer reads the printer’s selections back into the provider. This does not change slicer tool remapping or start a print.</p></div>'
            );
            tab.prepend(panel);
            ko.applyBindings(self, panel[0]);
            self.spoolManagerPanelInstalled = true;
        }

        function installSpoolManagerSidebar() {
            var sidebar = $("#sidebar_spool_select");
            if (!sidebar.length) return;
            // Provider rows are regenerated when a spool changes. Delegate
            // interaction and observe replacement rows without rebinding them.
            sidebar.on("click.rme keydown.rme", ".spool-label", function (event) {
                if (event.type === "keydown" && event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                var context = ko.contextFor(this);
                if (context && context.$index) {
                    self.openNativeSpoolSelector({tool: Number(ko.unwrap(context.$index))});
                }
            });
            function refreshSidebar() {
                var active = self.activeTool().physical;
                sidebar.find(".spool-label").each(function () {
                    var context = ko.contextFor(this);
                    if (!context || !context.$index) return;
                    var tool = Number(ko.unwrap(context.$index));
                    var label = $(this), attributes = {role: "button", tabindex: "0", title: "Select spool for T" + tool};
                    Object.keys(attributes).forEach(function (key) {
                        if (label.attr(key) !== attributes[key]) label.attr(key, attributes[key]);
                    });
                    var parent = label.parent();
                    var selected = active !== null && active !== undefined && Number(active) === tool;
                    if (parent.hasClass("rme-sidebar-tool-active") !== selected) {
                        parent.toggleClass("rme-sidebar-tool-active", selected);
                    }
                });
            }
            self.activeTool.subscribe(refreshSidebar);
            var observer = new MutationObserver(refreshSidebar);
            observer.observe(sidebar[0], {childList: true, subtree: true});
            refreshSidebar();
        }

        function ensureRmeSpoolMappingPanel() {
            var dialog = $("#rme-spool-mapping-panel");
            if (dialog.length) return dialog;
            var host = $("#rme-spool-mapping-host");
            if (!host.length) return dialog;
            dialog = $(
                '<section id="rme-spool-mapping-panel" class="rme-card" tabindex="-1" aria-label="Spool mapping">' +
                '<h4>Spool mapping</h4><p data-bind="text: spoolOwnershipText"></p>' +
                '<div><div class="rme-mapping-toolbar">' +
                '<p>Choose a same-material spool from <strong data-bind="text: mappingProviderName"></strong>. Changes are staged until Save and apply.</p></div>' +
                '<div class="rme-routing-cards" data-bind="foreach: spoolSelectionRows"><section class="rme-route-card" data-bind="css: {\'rme-spool-mapping-dirty\': dirty}">' +
                '<div class="rme-route-source"><span class="rme-spool-swatch" data-bind="style: {backgroundColor: $root.mappingColor(loaded && loaded.color)}"></span><strong data-bind="text: \'T\' + tool"></strong> ' +
                '<span data-bind="text: $root.loadedFilamentLabel(loaded)"></span><span class="rme-route-arrow">→</span><span data-bind="text: $root.mappingSelectionLabel($data)"></span></div>' +
                '<label>Search all matching spools <input type="search" data-bind="textInput: search" placeholder="Name, brand, color or spool ID"></label>' +
                '<small data-bind="text: visibleSpools().length + \' shown / \' + filteredSpools().length + \' matching spools\'"></small>' +
                '<div class="rme-route-choices" data-bind="foreach: visibleSpools"><button type="button" class="btn rme-tool-choice" data-bind="css: {selected: String($parent.selected()) === String(database_id)}, attr: {\'aria-pressed\': String($parent.selected()) === String(database_id)}, click: function() {$root.chooseMappingSpool($parent, $data);}">' +
                '<span class="rme-spool-swatch" data-bind="style: {backgroundColor: $root.mappingColor($data.color)}"></span><span data-bind="text: $root.spoolLabel($data)"></span></button></div>' +
                '<button type="button" class="btn btn-mini" data-bind="visible: moreSpools, click: showMore">Show 30 more</button>' +
                '<p class="text-warning" data-bind="visible: !availableSpools().length">No matching spools, or loaded material is unknown. Refresh the printer loadout/inventory first.</p>' +
                '<button class="btn btn-mini" data-bind="click: function() {selected(null); $root.changeSpoolSelection($data);}">Unassign</button> ' +
                '<button class="btn btn-mini" data-bind="click: $root.createSpoolForMappingRow">Create new…</button></section></div>' +
                '<p class="help-block">Only matching known materials may be assigned. Brand and color are shown for review; specialty material names remain distinct.</p></div>' +
                '<div class="rme-mapping-actions">' +
                '<button class="btn btn-primary" data-bind="click: applySpoolSelections, enable: hasDirtySpoolSelections">Save and apply spool mapping</button>' +
                '<button class="btn" data-bind="visible: hasToolmapPrompt, click: showToolMapping">Review print tool mapping</button></div></section>'
            ).appendTo(host);
            ko.applyBindings(self, dialog[0]);
            return dialog;
        }

        function ensureDownloadChoiceDialog() {
            var dialog = $("#rme-storage-download-choice");
            if (dialog.length) return dialog;
            dialog = $(
                '<div id="rme-storage-download-choice" class="modal hide fade" tabindex="-1">' +
                '<div class="modal-header"><button type="button" class="close" data-dismiss="modal">&times;</button><h3>Download printer file</h3></div>' +
                '<div class="modal-body"><p class="rme-download-name"></p><p>The printer copy is always staged safely on the Pi first.</p></div>' +
                '<div class="modal-footer"><button class="btn" data-dismiss="modal">Cancel</button>' +
                '<button class="btn rme-download-pi">Download to Pi</button>' +
                '<button class="btn btn-primary rme-download-device">Download to device</button></div></div>'
            ).appendTo(document.body);
            dialog.find(".rme-download-pi").on("click", function () {
                dialog.modal("hide");
                self.storageDownloadToPi(self.downloadChoiceEntry());
            });
            dialog.find(".rme-download-device").on("click", function () {
                dialog.modal("hide");
                self.storageDownloadToDevice(self.downloadChoiceEntry());
            });
            return dialog;
        }

        function ensureDownloadProgressDialog() {
            var dialog = $("#rme-storage-download-progress");
            if (dialog.length) return dialog;
            dialog = $(
                '<div id="rme-storage-download-progress" class="modal hide fade" tabindex="-1">' +
                '<div class="modal-header"><h3>Downloading printer file</h3></div>' +
                '<div class="modal-body"><div class="progress progress-striped active"><div class="bar" style="width:0%"></div></div>' +
                '<p class="rme-download-progress-text">Waiting for the printer transfer queue…</p></div>' +
                '<div class="modal-footer"><button class="btn rme-download-progress-close" data-dismiss="modal">Close</button></div></div>'
            ).appendTo(document.body);
            dialog.find(".rme-download-progress-close").on("click", function () {
                self.activeDownloadJobId = null;
            });
            return dialog;
        }

        function nativeFileTree() {
            var roots = [];
            var folders = {};
            var origin = (self.state().host || {}).printer_file_origin || "sdcard";
            function childrenFor(parts) {
                if (!parts.length) return roots;
                var path = parts.join("/");
                if (!folders[path]) {
                    var parent = childrenFor(parts.slice(0, -1));
                    var folder = {
                        type: "folder", typePath: ["folder"], name: parts[parts.length - 1],
                        display: parts[parts.length - 1], path: path, origin: origin,
                        children: [], size: 0, date: null, rme: true
                    };
                    folders[path] = folder;
                    parent.push(folder);
                }
                return folders[path].children;
            }
            ko.utils.arrayForEach((self.storage().native_files || []), function (item) {
                var parts = String(item.path || "").split("/").filter(Boolean);
                if (!parts.length) return;
                var filename = parts.pop();
                childrenFor(parts).push({
                    type: item.category === "model" ? "model" : "machinecode",
                    typePath: item.category === "model" ? ["model", "rme_artifact"] : ["machinecode", "gcode"],
                    name: filename, display: filename, path: parts.concat([filename]).join("/"),
                    origin: origin, size: Number(item.size || 0),
                    date: item.date == null ? null : Number(item.date), rme: true,
                    refs: {resource: OctoPrint.getBlueprintUrl("rme_compatibility") + "storage/download"}
                });
            });
            return roots;
        }

        function installFileManagerBridge() {
            if (self.fileManagerBridgeInstalled || !self.files) return;
            self.fileManagerBridgeInstalled = true;
            var originalFromResponse = self.files.fromResponse;
            self.files.fromResponse = function (response, params) {
                var result;
                if (!(self.state().supported && self.storage().supported)) {
                    result = originalFromResponse.call(self.files, response, params);
                } else {
                    var merged = $.extend({}, response);
                    if ((self.state().host || {}).printer_file_origin === "printer") {
                        // 2.0's response is keyed by storage, not one flat list.
                        // Preserve local/cloud blocks and native capability/usage
                        // metadata; replace only the printer's directory tree.
                        merged.printer = $.extend({key: "printer", name: "Printer",
                            capabilities: {}, usage: {}}, response.printer || {});
                        merged.printer.files = nativeFileTree();
                        delete merged.sdcard;
                    } else {
                        merged.files = (response.files || []).filter(function (entry) {
                            return entry.origin !== "sdcard" && entry.origin !== "printer";
                        }).concat(nativeFileTree());
                    }
                    result = originalFromResponse.call(self.files, merged, params);
                }
                window.setTimeout(decorateOctoprintFirmwareEntries, 0);
                return result;
            };
            var originalDownloadLink = self.files.downloadLink;
            self.files.downloadLink = function (entry) {
                return entry && entry.rme ? "#" : originalDownloadLink.call(self.files, entry);
            };
            var originalEnableMove = self.files.enableMove;
            self.files.enableMove = function (entry) {
                return entry && entry.rme ? true : originalEnableMove.call(self.files, entry);
            };
            var originalShowMoveDialog = self.files.showMoveDialog;
            self.files.showMoveDialog = function (entry, event) {
                if (!entry || !entry.rme) return originalShowMoveDialog.call(self.files, entry, event);
                self.storageMove({path: "/" + String(entry.path).replace(/^\//, ""), name: entry.name});
            };
            var originalRemoveEntry = self.files._removeEntry;
            self.files._removeEntry = function (entry, event) {
                if (!entry || !entry.rme) return originalRemoveEntry.call(self.files, entry, event);
                return self.command("storage_delete", {path: "/" + String(entry.path).replace(/^\//, "")})
                    .done(function () { self.files.requestData(); });
            };
            var originalEnableSelect = self.files.enableSelect;
            var originalEnableSelectAndPrint = self.files.enableSelectAndPrint;
            var originalEnableSlicing = self.files.enableSlicing;
            self.files.enableSelect = function (entry) {
                if (!entry) return false;
                return entry && entry.rme && entry.type !== "machinecode" ? false :
                    originalEnableSelect.apply(self.files, arguments);
            };
            self.files.enableSelectAndPrint = function (entry) {
                if (!entry) return false;
                return entry && entry.rme && entry.type !== "machinecode" ? false :
                    originalEnableSelectAndPrint.apply(self.files, arguments);
            };
            if (typeof originalEnableSlicing === "function") {
                self.files.enableSlicing = function (entry) {
                    return entry && entry.rme ? false : originalEnableSlicing.apply(self.files, arguments);
                };
            }
            $(document).off("click.rmeStorageDownload", "#files .btn-files-download")
                .on("click.rmeStorageDownload", "#files .btn-files-download", function (event) {
                    var entry = ko.dataFor(this);
                    if (!entry || !entry.rme) return;
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    self.storageDownload({
                        path: "/" + String(entry.path).replace(/^\//, ""), name: entry.name
                    });
                });
            $(document).off("click.rmeLocalFirmware", "#files .rme-local-firmware-action")
                .on("click.rmeLocalFirmware", "#files .rme-local-firmware-action", function (event) {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    var entry = ko.dataFor($(this).closest(".entry, li")[0]);
                    if (!isOctoprintFirmwareEntry(entry)) return;
                    self.octoprintFirmwareEntry(entry);
                    ensureOctoprintFirmwareDialog().find(".rme-firmware-name")
                        .text(entry.display || entry.name || entry.path);
                    ensureOctoprintFirmwareDialog().modal("show");
                });
        }

        function isOctoprintFirmwareEntry(entry) {
            return !!entry && entry.origin === "local" && entry.type !== "folder" &&
                /\.bbf$/i.test(String(entry.path || entry.name || ""));
        }

        function decorateOctoprintFirmwareEntries() {
            $("#files .entry, #files li").each(function () {
                var row = $(this);
                var entry = ko.dataFor(this);
                if (!isOctoprintFirmwareEntry(entry) || row.find(".rme-local-firmware-action").length) return;
                var host = row.find(".btn-group").last();
                if (!host.length) host = row;
                $('<button type="button" class="btn btn-mini rme-local-firmware-action" title="Firmware actions"><i class="fa fa-microchip"></i> Firmware</button>')
                    .appendTo(host);
            });
        }

        function ensureOctoprintFirmwareDialog() {
            var dialog = $("#rme-octoprint-firmware-dialog");
            if (dialog.length) return dialog;
            dialog = $(
                '<div id="rme-octoprint-firmware-dialog" class="modal hide fade" tabindex="-1">' +
                '<div class="modal-header"><button type="button" class="close" data-dismiss="modal">&times;</button><h3>Printer firmware</h3></div>' +
                '<div class="modal-body"><p class="rme-firmware-name"></p><p>Use this BBF from OctoPrint’s local Files storage. The guarded RME transfer remains blocked while printing or while another printer transfer owns the latch.</p></div>' +
                '<div class="modal-footer"><button class="btn" data-dismiss="modal">Cancel</button>' +
                '<button class="btn rme-fw-stage">Upload candidate</button>' +
                '<button class="btn btn-danger rme-fw-flash">Upload and flash…</button></div></div>'
            ).appendTo(document.body);
            dialog.find(".rme-fw-stage").on("click", function () {
                self.stageOctoprintFirmware(false);
            });
            dialog.find(".rme-fw-flash").on("click", function () {
                if (window.confirm("Upload, verify, and hand this firmware to the bootloader? The printer will reboot only after verification.")) {
                    self.stageOctoprintFirmware(true);
                }
            });
            return dialog;
        }

        function scheduleCoreWorkflowRender() {
            if (coreRenderPending) return;
            coreRenderPending = true;
            (window.requestAnimationFrame || function (callback) { return window.setTimeout(callback, 16); })(function () {
                coreRenderPending = false;
                renderCoreWorkflow();
            });
        }

        function renderCoreWorkflow() {
            var state = self.state();
            var workflow = state.workflow || {};
            var active = self.workflowVisible();
            var target = $("#state .progress").first();
            var overlay = target.find("#rme-workflow-overlay");
            var toolIndicator = $("#rme-active-tool-indicator");
            renderDashboardWorkflow(active, workflow);
            if (!target.length) return;
            var pauseNotice = $("#rme-pause-reason");
            if (!pauseNotice.length) {
                pauseNotice = $('<div id="rme-pause-reason" class="alert alert-warning" role="status"></div>');
                target.before(pauseNotice);
            }
            pauseNotice.text(self.pauseReasonText()).toggle(!!self.pauseReasonText());
            // Remove the separate workflow bar created by older plugin builds.
            // RME phases now temporarily occupy the normal OctoPrint progress
            // bar so there is only one progress display to follow.
            $("#rme-workflow-strip").remove();
            if (!toolIndicator.length) {
                toolIndicator = $('<div id="rme-active-tool-indicator"><span class="rme-color-dot"></span><span class="rme-active-tool-label"></span></div>');
                target.after(toolIndicator);
            }
            toolIndicator.toggle(self.activeToolVisible());
            if (self.activeToolVisible()) {
                toolIndicator.find(".rme-color-dot").css("background-color", self.activeToolColor());
                toolIndicator.find(".rme-active-tool-label").text(self.activeToolText());
                toolIndicator.attr("title", self.activeToolText());
            }
            if (!active || !self.dashboardWidgetEnabled("dashboard_rme_bar")) {
                target.removeClass("rme-workflow-active rme-workflow-indeterminate");
                overlay.remove();
                return;
            }
            if (!overlay.length) {
                overlay = $('<div id="rme-workflow-overlay"><div class="rme-workflow-bar"></div><div class="rme-workflow-label"></div></div>');
                target.append(overlay);
            }
            var progress = Number(workflow.progress);
            var determinate = isFinite(progress);
            target.addClass("rme-workflow-active").toggleClass("rme-workflow-indeterminate", !determinate);
            overlay.find(".rme-workflow-bar").css("width", determinate ? Math.max(0, Math.min(100, progress)) + "%" : "100%");
            var started = Number(workflow.phase_started_at || workflow.received_at || 0) * 1000;
            var elapsed = started ? formatDuration(Math.max(0, Math.floor((Date.now() - started) / 1000))) : "";
            var label = self.workflowTitle() + " — " + (workflow.message || self.workflowState());
            if (determinate) label += " · " + progress + "%";
            if (elapsed) label += " · " + elapsed;
            overlay.find(".rme-workflow-label").text(label).attr("title", label);
        }

        function renderDashboardWorkflow(active, workflow) {
            var root = $("#tab_plugin_dashboard");
            if (!root.length) return;
            var settings = (((self.settings || {}).settings || {}).plugins || {}).rme_compatibility || {};
            var circle = root.find("#rme-dashboard-progress");
            var fan = root.find(".dashboard_threeQuarterGauge").filter(function () {
                return String($(this).attr("data-bind") || "").indexOf("'fan'") >= 0;
            }).first();
            if (!self.state().connected || !self.state().supported ||
                !self.dashboardWidgetEnabled("dashboard_rme_progress")) {
                circle.remove();
                refreshDashboardGrid(root);
                return;
            }
            if (!circle.length) {
                circle = $('<div id="rme-dashboard-progress" class="dashboardGridItem dashboard_threeQuarterGauge rme-dashboard-gauge" role="group" aria-label="RME workflow progress">' +
                    '<svg width="140" height="140" viewBox="0 0 140 140" role="img" aria-label="RME">' +
                    '<path class="bg rme-dashboard-track" stroke="#ccc" fill="none" />' +
                    '<path class="dashboardGauge rme-dashboard-workflow-gauge" stroke="#09c" fill="none" />' +
                    // Same vector as firmware src/gui/res/svg/rme_host_16x16.svg.
                    '<svg class="rme-dashboard-logo" x="36%" y="36%" width="28%" height="28%" viewBox="0 0 16 16">' +
                    '<circle cx="8" cy="8" r="7" fill="#ffffff" />' +
                    '<path fill="#4b2e83" d="M4.5 3.5h4.1c2.05 0 3.4 1.18 3.4 3.02 0 1.31-.68 2.28-1.86 2.72l2.18 3.26H9.75L7.9 9.55H6.75v2.95H4.5zm2.25 1.85v2.42h1.6c.88 0 1.4-.44 1.4-1.22 0-.77-.52-1.2-1.4-1.2z" />' +
                    '</svg>' +
                    '<text class="dashboardGauge rme-dashboard-percentage" font-size="20" x="50%" y="73%" dominant-baseline="middle" text-anchor="middle" fill="#08c"></text>' +
                    '</svg><div class="rme-gauge-label rme-dashboard-workflow-caption"></div></div>');
            }
            var area = dashboardGaugeGrid(root, fan);
            if (!area.length) { circle.remove(); return; }
            if (circle.parent()[0] !== area[0]) circle.appendTo(area);
            var arc = "M31.82 108.18a54 54 0 1 1 76.36 0", arcLength = 254.47;
            if (fan.length) {
                if (circle.prev()[0] !== fan[0]) circle.insertAfter(fan);
                // Match geometry; Dashboard's stylesheet owns responsive sizing.
                var fanSvg = fan.children("svg").first();
                var nativeGauge = fanSvg.find("path.dashboardGauge").first();
                arc = nativeGauge.attr("d") || arc;
                arcLength = parseFloat(nativeGauge.attr("stroke-dasharray")) || arcLength;
                circle.children("svg").attr("viewBox", fanSvg.attr("viewBox") || "0 0 140 140");
            }
            var raw = self.workflowProgress();
            var progress = Number(raw);
            var determinate = active && raw !== null && raw !== undefined && isFinite(progress);
            var bounded = determinate ? Math.max(0, Math.min(100, progress)) : 0;
            var label = active ? self.workflowTitle() + " — " + (workflow.message || self.workflowState()) : "Ready";
            if (determinate) label += " · " + Math.round(bounded) + "%";
            circle.toggleClass("rme-dashboard-workflow-active", active)
                .toggleClass("rme-dashboard-workflow-indeterminate", active && !determinate);
            circle.find(".rme-dashboard-track, .rme-dashboard-workflow-gauge").attr("d", arc);
            circle.find(".rme-dashboard-workflow-gauge").attr({
                "stroke-dasharray": arcLength, "stroke-dashoffset": arcLength * (1 - bounded / 100)
            });
            var points = active ? self.workflowPointText() : null;
            var value = points || (determinate ? Math.round(bounded) + "%" : (active ? "…" : ""));
            fitDashboardValue(circle.find(".rme-dashboard-percentage"), value, value.length > 7 ? 14 : 20);
            circle.find(".rme-dashboard-workflow-caption").text(active ? "RME" : "Ready");
            circle.attr("title", label).attr("aria-label", label);
            refreshDashboardGrid(root);
        }

        function updateCorePrintClock() {
            var reported = Number(ko.unwrap(self.printerState.printTime));
            var stateName = String(ko.unwrap(self.printerState.stateString) || "").toLowerCase();
            var running = !!(
                ko.unwrap(self.printerState.isPrinting) ||
                ko.unwrap(self.printerState.isPausing) ||
                ko.unwrap(self.printerState.isResuming) ||
                ko.unwrap(self.printerState.isCancelling) ||
                /^(starting|printing|pausing|resuming|cancelling|finishing)/.test(stateName)
            );
            var sources = $("[data-bind*='printTimeString']").filter(function () {
                return String($(this).attr("data-bind") || "").indexOf("printTimeLeftString") < 0;
            });

            if (!running || !isFinite(reported)) {
                self.corePrintClock = null;
                sources.css("display", "");
                $(".rme-smoothed-print-time").remove();
                return;
            }

            var now = Date.now();
            var clock = self.corePrintClock;
            if (!clock || reported + 2 < clock.lastReported) {
                clock = self.corePrintClock = {
                    anchorAt: now,
                    anchorTime: Math.max(0, reported),
                    lastReported: reported
                };
            }

            var expected = clock.anchorTime + (now - clock.anchorAt) / 1000;
            // Server progress can correct the display forward. Blocking G-code
            // often republishes an unchanged or older value, which must never
            // pull the locally advancing clock backward.
            if (reported > expected) {
                clock.anchorAt = now;
                clock.anchorTime = reported;
                expected = reported;
            }
            clock.lastReported = reported;

            var elapsed = Math.max(0, Math.floor(expected));
            var label = typeof window.formatDuration === "function"
                ? window.formatDuration(elapsed)
                : formatDurationLong(elapsed);
            sources.each(function () {
                var source = $(this);
                var display = source.next(".rme-smoothed-print-time");
                if (!display.length) {
                    display = $('<span class="rme-smoothed-print-time" aria-live="off"></span>');
                    source.after(display);
                }
                source.css("display", "none");
                display.text(label);
            });
        }

    }

    function reconcileSnapshot(previous, next) {
        if (previous === next) return previous;
        if (!previous || !next || typeof previous !== 'object' || typeof next !== 'object' ||
                Array.isArray(previous) !== Array.isArray(next)) return next;
        var keys = Object.keys(next), unchanged = keys.length === Object.keys(previous).length;
        var result = Array.isArray(next) ? [] : {};
        keys.forEach(function (key) {
            result[key] = reconcileSnapshot(previous[key], next[key]);
            if (!Object.prototype.hasOwnProperty.call(previous, key) || result[key] !== previous[key]) unchanged = false;
        });
        return unchanged ? previous : result;
    }

    function formatDuration(seconds) {
        var minutes = Math.floor(seconds / 60);
        var remainder = seconds % 60;
        return minutes ? minutes + "m " + remainder + "s" : remainder + "s";
    }
    function formatDurationLong(value) {
        var seconds = Math.max(0, Math.floor(Number(value) || 0));
        var days = Math.floor(seconds / 86400);
        var hours = Math.floor((seconds % 86400) / 3600);
        var minutes = Math.floor((seconds % 3600) / 60);
        var remainder = seconds % 60;
        if (days) return days + "d " + hours + "h";
        if (hours) return hours + "h " + minutes + "m";
        if (minutes) return minutes + "m " + remainder + "s";
        return remainder + "s";
    }
    function formatDistance(value) {
        var meters = Math.max(0, Number(value) || 0);
        if (meters >= 1000) return (meters / 1000).toLocaleString(undefined, {maximumFractionDigits: 2}) + " km";
        if (meters >= 1) return meters.toLocaleString(undefined, {maximumFractionDigits: 1}) + " m";
        return (meters * 100).toLocaleString(undefined, {maximumFractionDigits: 1}) + " cm";
    }
    function makeLightProfile(key, label, deepIdle, idle, active, printing) {
        return {
            key: key, label: label,
            supported: ko.observable(true),
            deepIdle: ko.observable(deepIdle), idle: ko.observable(idle),
            active: ko.observable(active), printing: ko.observable(printing)
        };
    }
    function applyPackedBrightness(profile, packed) {
        // Buddy's current LightState enum is deep_idle=0 through printing=3,
        // and light_state_shift() is state * 8.  The wire value is therefore
        // 0xPPAAIIDD: deep idle is the least-significant byte.
        var value = Number(packed) >>> 0;
        profile.deepIdle(value & 0xff);
        profile.idle((value >>> 8) & 0xff);
        profile.active((value >>> 16) & 0xff);
        profile.printing((value >>> 24) & 0xff);
    }
    function applyDecodedBrightness(profile, states, channel) {
        var names = ["deep_idle", "idle", "active", "printing"];
        var values = [];
        for (var index = 0; index < names.length; index++) {
            var record = states && states[names[index]];
            var value = record && Number(record[channel]);
            if (!Number.isFinite(value) || value < 0 || value > 100) return false;
            values.push(value);
        }
        profile.deepIdle(values[0]);
        profile.idle(values[1]);
        profile.active(values[2]);
        profile.printing(values[3]);
        return true;
    }
    function packBrightness(profile) {
        function byte(value) { return Math.max(0, Math.min(100, Number(value) || 0)); }
        return (
            byte(profile.deepIdle()) + byte(profile.idle()) * 0x100 +
            byte(profile.active()) * 0x10000 + byte(profile.printing()) * 0x1000000
        );
    }
    function formatBytes(bytes) {
        var value = Number(bytes || 0);
        if (value < 1024) return value + " B";
        if (value < 1024 * 1024) return (value / 1024).toFixed(1) + " KiB";
        return (value / (1024 * 1024)).toFixed(1) + " MiB";
    }
    function responseError(xhr) {
        var response = xhr && xhr.responseJSON;
        var message = response && (response.error || response.description || response.message);
        if (!message && xhr && xhr.responseText) {
            // Older OctoPrint/proxy error handlers may still return HTML.
            message = $("<div>").html(xhr.responseText).text().replace(/\s+/g, " ").trim();
        }
        if (!message) message = (xhr && xhr.statusText) || "Unknown error";
        return xhr && xhr.status ? "HTTP " + xhr.status + ": " + message : message;
    }
    function toHexColor(value) {
        if (typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value)) return value;
        var numeric = Math.max(0, Math.min(0xffffff, Number(value) || 0));
        return "#" + ("000000" + numeric.toString(16)).slice(-6);
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: RmeCompatibilityViewModel,
        dependencies: ["settingsViewModel", "loginStateViewModel", "printerStateViewModel", "filesViewModel", "temperatureViewModel"],
        elements: ["#navbar_plugin_rme_compatibility", "#navbar_plugin_rme_compatibility_light",
            "#tab_plugin_rme_compatibility", "#tab_plugin_rme_compatibility_objects", "#settings_plugin_rme_compatibility"]
    });
});
