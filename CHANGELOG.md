# Changelog

## 0.1.0b169 — 2026-12-19

- Add 9.2.0-RME release discovery and BBF model validation, including CORE One L INDX and separate localized MINI builds.
- Hold local text jobs for the printer's firmware and G-code compatibility checks, even without tool mapping. Resolve warnings on the LCD or in OctoPrint. Fatal checks cannot be overridden. Confirm the chosen physical tools before streaming.
- Show predicted purge bucket overflow before a print and surface mid-print bucket prompts on supported printers. Use the tool-change index when a slicer omits the total. Ignore applies only to the current print.
- Show bucket fill, XL chamber heater status and supported XL fan controls using live capabilities. Older firmware keeps its existing startup path.

## 0.1.0b168 — 2026-11-20

- Retire cached live-control/chamber capabilities on startup and every fresh machine snapshot. Firmware that does not advertise them keeps standard M140/M104/M141 G-code, rather than losing heater requests to unsupported RME service commands after reflashing.
- Require a current RME lease before translating explicit operator controls; retain native G-code when the live service is unavailable.
- Add a dock-fan control and advertised priority routing for M106/M107 P6, so updated firmware can apply it during waits. Keep mandatory hot-tool cooldown policy and actual PWM readback authoritative.

## 0.1.0b167 — 2026-11-20

- Expire one-shot paused/resuming printer status notices such as “Retracting filament”, and retire them immediately on confirmed resume without hiding faults or active workflows.
- Advance OctoPrint's native resume-completion marker immediately after confirmed physical firmware resume, without waiting for another session poll or unrelated command acknowledgement.
- Re-kick the queue when an intentionally suppressed resume macro would otherwise leave it stranded, including after real command ACKs or release of a foreign job hold. Long scripts advance in bounded, coalesced batches.
- Prevent periodic host M117/M73 display updates from starving resume completion; preserve file G-code, explicit API/terminal commands, real ACK handling, safety controls and foreign job holds.
- Scope completion work to the same connection, job and control revision, and expire old completion flags before the next pause/resume cycle. Firmware reheating, priming and positioning remain unchanged.

## 0.1.0b166 — 2026-11-17

- Support OctoPrint 2.0's serial connector, reconnect parameters and baud settings without reusing stale connections or changing saved AUTO preferences.
- Adapt native printer storage and the Files view to the 2.0 storage-keyed response, preserving local and third-party storages.
- Route 2.0 native printer uploads through verified RME FILE transfers with exclusive ownership, bounded progress updates and exactly-once completion/temporary-source cleanup.
- Retain 1.11 compatibility and qualify both real host APIs plus authenticated 2.0 browser/CSRF/Settings integration without touching a live printer.
- Reconcile LCD pause/resume completion with host queue markers and invalidate stale callbacks so a completed resume cannot replay an old pause or retain the runout banner.

## 0.1.0b165 — 2026-11-16

- Add an INDX-only Pellet ejection setting: Entry + Exit (default) or Entry Only, saved on the printer through a guarded RME service command.
- Synchronize the selected value with firmware full/delta readback, including changes made on the LCD. Zero/default is recognized as supported, not missing.
- Keep the control hidden on older/non-INDX firmware. This changes exit pellet ejection only, not purge volume, forced slicer ejections, calibration cleaning, or thermal protections.
- Show the native chamber-temperature wait lifecycle and current/target status; close it on completion, skip or cancellation without changing heating policy.

## 0.1.0b164 — 2026-11-16

- Continue cancellation cleanup when startup ABORT or native review cancellation cannot be sent. Release the RME review hold even when the transport is closing, and publish the cleared startup state.
- Attempt each owned startup-boundary hold independently so one failing owner cannot strand the remaining holds. Preserve foreign counted holds and make repeated cleanup a no-op.
- Verify the failure paths against real OctoPrint 1.11.4 counted-hold behavior; retain the b163 print-start review/progress race fixes.

## 0.1.0b163 — 2026-11-15

- Prevent host-generated M73 progress updates from starting firmware printing before the startup mapping/fallback review. Preserve actual file commands and progress updates after approval.
- When firmware has already entered printing before review, show the cancel/restart recovery message instead of asking the user to close a nonexistent dialog.

## 0.1.0b162 — 2026-11-15

- Explain failed tool-offset calibration as a failure and mirror all firmware-reported recovery choices, including Retry/Cancel where offered. Explain dismissal only when Continue is the sole reported action; never replace a retryable phase with a Continue-only prompt.
- Show an explicit persistent material-start warning when ContinuousPrint reports a SpoolManager validation block, including the reported tool/spool and corrective action. Retain the material check and escape provider-supplied text.
- Recover terminal cancellation when suppressed cancel-script commands strand OctoPrint's final completion marker after the file is already marked done. Advance through core's normal queue path, preserving real commands, acknowledgements and foreign holds; never fake an ACK or force the host state.

## 0.1.0b161 — 2026-11-15

- Correct Dashboard's native fan ring at zero speed: Off now draws an empty ring rather than an almost-full ring. Preserve native nonzero/unknown formatting and live gauge geometry.

## 0.1.0b160 — 2026-11-14

- Allow future same-machine firmware versions, including new major versions, without a plugin allowlist update. Preserve known historical model/version exclusions, validate supported BBF headers and embedded machine/checksum, and require repository-owned application manifests for future automatic downloads. Bootloader signature/board checks remain authoritative; this does not patch the already installed 6.9.2 validator.

## 0.1.0b159 — 2026-11-14

- Consolidate USB navigation, filtering, selection and file actions around the file list; move upload and advanced partial-file cleanup into expandable sections.
- Add select-all, bulk move and bulk delete. Folder deletion requires explicit confirmation of its contents, preflights the complete selection and deletes children before their parent folders. Protect the USB root and firmware/transfer metadata, bound traversal, and stop with a partial-result count on the first failure. Hidden/protected entries not exported by older firmware are never guessed or force-removed.
- Add Delete from Pi for completed printer downloads without touching the printer's source copy. Retain deletion permissions and reject unsafe or active download identifiers.
- Preserve b158 fan-off readback and probing point counts, plus the completed tool-change gauge from b157.
- Known firmware limitation: installed 6.9.2's version whitelist can reject 8.x at remote flash handoff even after a correct upload. This plugin does not bypass machine/signature checks or claim a rejected flash succeeded.

## 0.1.0b158 — 2026-11-13

- Synchronize Dashboard's native Fan Speed gauge from fresh firmware fan PWM, including zero and firmware-internal calibration changes, instead of leaving a stale 100% indication.
- Show explicit bed-leveling point counts (for example, 3/25) in the RME Dashboard gauge with updated firmware. Keep percentage fallback for older firmware without point counts.

## 0.1.0b157 — 2026-11-13

- Show planned tool changes as completed/total, filling the Dashboard gauge from 0/total to total/total instead of draining with the remaining count. Keep firmware remaining-count telemetry unchanged.

## 0.1.0b156 — 2026-11-05

- Recognize the verified 8.0.0 RME releases for CORE One, CORE One L, INDX, MK4-family and MK3.5-family printers, and 8.0.1 for XL and MINI, including MINI language variants.
- Negotiate `tune_delta=1` and merge sequenced, changed-value tune responses during periodic polling. Keep explicit queries and legacy firmware on full snapshots. Recover from missing/out-of-order replies and reconnects with full state, with a periodic 30-second full refresh.

## 0.1.0b155 — 2026-11-04

- Send session keepalives out of band during Starting, including the firmware's protected validation-wait screen. A queued display command cannot block lease renewal and cause firmware to cancel startup after 30 seconds.
- Recheck the live startup token, hold, and connector state after preparation, validation, and release acknowledgements. Late callbacks cannot start a cancelled job or cancel a replacement job. Preserve event-only connector support.
- Add cancellation/replacement regressions and a real-OctoPrint Starting-state transport regression. No companion firmware changes are required for this fix.

## 0.1.0b154 — 2026-11-04

- Keep provider profile IDs separate from material families. Repair missing printer-side material metadata from an exact provider association before review/startup, including opaque IDs and the eighth ad-hoc spool. Require firmware capability and an atomic expected-profile check; never relabel a different spool or an active print.
- Preserve actual firmware reports until repair is acknowledged. Use explicit provider material for legacy mapping/spool-join comparisons instead of guessing a polymer from profile-name prefixes. Keep genuine material mismatches blocked.
- Do not send firmware pause/resume/cancel/progress for inert Continuous Print helper jobs when no firmware print exists. Active firmware jobs retain recovery controls.
- Companion firmware lets a new review replace an old finished/cancelled print result screen while protecting unrelated dialogs and active jobs.

## 0.1.0b153 — 2026-11-02

- Keep RME gauges in Dashboard's existing gauge grid and inherit its responsive
  SVG sizing. Neutralize native last-row offsets only while that grid contains
  RME items, since Dashboard's offset count does not include injected gauges.
- Put gauge captions and sensor details below the rings, explicitly size value
  text against Dashboard's blanket font rules, and bound long numeric values.
- Keep session recovery queries out of the ACK-blocked job queue during
  cancellation and finishing too. A terminal firmware snapshot can finish
  OctoPrint's normal cancellation callback without dismissing the printer's
  result screen or waiting for background filtration. Motion/stopping states
  still cannot finish cancellation early.

## 0.1.0b152 — 2026-10-25

- Register RME progress-circle, workflow-bar, tool-change and optional sensor
  visibility toggles in Dashboard's native enabled/disabled widget settings.
  They share persisted RME settings with the fallback RME settings controls.
- Add read-only dock, heatbreak and controller fan percentage/RPM gauges,
  part-cooling RPM, and Buddy/head MCU, board, heatbreak, head-ambient and
  chamber temperatures when reported by companion firmware. Extra sensors
  default off, follow Dashboard's temperature units, and show unavailable for
  missing or stale readings. PWM percentage is not inferred from RPM.
- Replace the Dashboard tool-change text card with a native-style circular
  gauge showing remaining/total. Prints with no planned changes show `0/0`
  with a full ring; unknown/inactive data is not shown as a known zero.
- Send capability-checked planned tool-change counts with host progress for
  the companion serial LCD's fourth statistics item. Pending/stale/different
  files are cleared rather than guessed. The LCD shows it only above zero.

## 0.1.0b151 — 2026-10-25

- Display Obico's automatic failure/spaghetti-detection pause reason using its
  command event and `initiator=system`. Distinguish manual/API and unspecified
  Obico pauses; do not infer spaghetti from a generic pause. Evidence expires
  and is cleared on resume or a new job.
- Dismiss the mapper immediately after the matching approved commit while
  retaining the execution hold during NFV validation. With companion firmware
  advertising `serial_prepare=1`, keep its protected serial Preparing screen
  open without starting the timer or motion. Acknowledged, job-scoped release
  follows validation; cancellation, lease loss, and rejected acknowledgements
  cannot start job G-code. Older firmware retains validation-before-M75.
- Suppress OctoPod job notifications for Continuous Print's generated local
  automation scripts. Filter the notification boundary (including its
  PrinterStateChanged completion path), not core lifecycle events needed by
  Continuous Print. Real-file notifications and OctoPod's Test button remain.

## 0.1.0b150 — 2026-10-23

- Add a Dashboard/RME planned-tool-changes-remaining display, indexed from the
  actual streamed file in the background and updated from byte position and
  confirmed mapping. Initial pickup/repeated picks are excluded; manual tool
  operations and fallback interventions are not predicted.
- Guard native Cancel Object buttons/actions as well as the RME preview, and
  use the current connector for final-extrusion position checks. Rebuilding
  the native object list cannot re-enable a completed object's cancellation.
- Add firmware displayed/host progress readback and acknowledged progress
  values to distinguish host estimates, slicer percentages and transport lag.
  The reported 88%/93% mismatch still requires a corresponding progress trace.
- Synchronize printer-originated print-fan PWM and INDX dock-fan readback with
  matching firmware. Add a capability-checked print-fan percentage control.
- Keep all other tune controls live while preserving only the particular
  field being edited. Focusing an Apply button no longer freezes all drafts.
- Use read-only bindings for firmware-owned Auto PA and chamber switches.
- Refresh snapshots about every two seconds, recover dropped replies after
  a bounded timeout, and use the read-only service path on capable live sessions
  so heater waits do not block synchronization. Startup/transfer guards remain.
- Companion LCD fan/dock-fan and bed-temperature editors now follow remote
  changes while open, except during an active edit.

## 0.1.0b149 — 2026-10-23

- Run NFV 3.3.1's explicit validation gate immediately after mapping approval,
  before M75. This prevents serial-print inactivity completion while validation
  is still running. NFV's first-command gate reuses the result; failed checks
  and cancelled/replaced reviews cannot start the printer.
- Release the mapping hold outside the state lock: connector callbacks and
  other plugins can receive metadata without lock overlap during startup.
- Install NFV 3.3.1 as well for block-based metadata parsing and the persistent
  validation-in-progress message. Older NFV retains its first-command gate.
- Plugin-only update; no additional firmware flashing required. Local globes
  and Benchy parsing benchmarks preserve metadata and are about 130x faster;
  hardware startup latency still needs confirmation.

## 0.1.0b148 — 2026-10-23

- Recover a missed cancellation-position callback when an active RME session
  confirms the printer is terminal and not paused/resuming. Post-print filtering
  is independent background work and does not block this recovery.
- Only reconcile a host already Cancelling. Use the normal OctoPrint callback
  and queue marker, not fake acknowledgements or a forced Operational state;
  moving/stopping printers and stale snapshots cannot be declared finished.
- Companion firmware corrects retained cancel/finish-screen lighting and
  the remaining implicit-tool OctoPrint compatibility paths. Flash the matching
  refreshed firmware for those firmware-side fixes; the plugin alone is not
  a replacement for them. Physical cancellation/lighting validation is pending.

## 0.1.0b147 — 2026-10-22

- Plugin-only release; no firmware update or reflashing required.

- Queue M75 immediately after a revision-matched review commit, before
  releasing the host mapping hold, so the firmware can enter serial-print
  mode without waiting for the first sliced startup command. Stale and
  unapproved reviews cannot trigger this transition.
- Move optional whole-file mesh/completion analysis to a bounded background
  cache warmed on file selection. Startup never waits for those scans; a
  cold cache keeps slicer probing and omits inferred completion capture for
  that job. Late analysis results cannot modify a running job.
- Save optional mapping defaults asynchronously after approval/release,
  retaining validation and preventing stale saves from replacing newer defaults.
- Verified: 403 Python tests, 18 browser suites and three real OctoPrint
  connector checks. Firmware screen timing and hardware latency remain unverified.

## 0.1.0b146 — 2026-10-22

- Plugin-only release; no firmware update or flashing required for these fixes.
- Correlate printer-file downloads with the requesting browser instance. Other
  devices and newly opened/reloaded browsers no longer automatically save a
  previously completed download. Explicit downloads of cached copies still work.
- Validate local-stream object cancellation against the actual file, print
  identity and final labeled extrusion across all layers. Reject finished
  objects, stale selections and unverifiable boundaries; update the RME UI
  from byte-position telemetry rather than height/time estimates.
- Preserve non-motion commands, including tool selection, heaters, extrusion
  modes and coordinate resets, through the compatible Cancel Object filter.
  Honor explicit object-stop boundaries even when its stop-tag setting is off.
  Tool changes and the entire shared purge/prime-tower sequence must be outside
  object spans. Unsafe/unlabeled files fail closed; user files are not rewritten.
- Verify the supplied dual-color Benchy against the real upstream filter.
  Its one labeled object and shared tool/tower boundaries pass; the unlabeled
  globes example still needs slicer object labels enabled. Native USB/SD M486
  completion handling is outside this host-side fix.
- Verified: 397 Python tests, 18 browser suites and three real OctoPrint
  startup/queue integration checks. Physical printer validation remains pending.

## 0.1.0b145 — 2026-10-22

- Reset browser mapping drafts when the job/review identity changes, even
  when both jobs use the same tool count. A previous incompatible mapping
  must not leave the next print's web approval disabled.
- Explain why approval is unavailable and keep native review readiness and
  material validation mandatory. The matching printer submission/commit
  gate is unchanged; no early printing or duplicate submission is allowed.
- Add a real browser regression for an eight-tool ASA/TPU print, including
  TPU/FLEX agreement, loading/editing/submitted states and new-job drafts.
- Companion firmware resolves TPU/FLEX family aliases for compatibility
  checks and shows actual loaded colors and material names instead of
  internal profile codes on the printer mapping screen and footer.

## 0.1.0b144 — 2026-10-22

- Gate startup at OctoPrint's tagged M110 boundary as well as the script hook.
  Continuous Print can suppress beforePrintStarted entirely; delayed lifecycle
  events must not allow motion before the LCD/web tool review opens.
- Use a separate counted startup hold so the sending hook never waits for an
  event worker holding the preparation lock. Transfer that hold only after
  successful preparation verifies any required review owns its own hold or
  has been approved. Failures remain held until cancellation cleanup.
- Keep M75/chamber metadata behind the review, not ahead of the startup M110.
  Preserve explicit control-file opt-outs and prevent late workers from
  recreating reviews after cancellation.
- Explain that an already-started serial job needs cancellation/restart if
  firmware rejects its late review; do not retry or permit unsafe remapping.
- Verified: 386 host tests, 15 browser suites and three real OctoPrint 1.11.8
  checks, including real startup/queue/hold code with scripts suppressed.
  The new regression fails against b143. Physical validation remains pending.
- Accompanying stable firmware refresh fixes status-LED dim/bright flicker
  during UI/configuration refresh; that firmware fix requires reflashing.

## 0.1.0b143 — 2026-10-22

- Share one preflight review between PrintStarted and beforePrintStarted,
  identified by the connector's actual file start time. Approval between the
  callbacks cannot create a second review; repeated prints still get reviewed.
- Process native review replies in wire order. Allow only one unacknowledged
  BEGIN and bound retries, preventing stale priority queries from building a
  review-command backlog. Stop creating reviews after the hold is released.
- Keep printer/web approval on the validated revision commit gate. Reject
  validator failures visibly, and do not strand a committed review if saving
  optional mapping defaults fails.
- Preserve Continuous Print control-file opt-outs and add regressions for
  approval timing, cancellation, repeated files, ordered replies, and failures.
- Verified with 383 host tests, 15 browser suites and real OctoPrint 1.11.8
  connector checks. Supervised physical-printer validation remains pending.

## 0.1.0b142 — 2026-10-21

- Inspect the connector's actual selected file at synchronous startup, rather
  than an asynchronous UI snapshot that may still describe the previous job.
  Respect the @pause / skip_validation / skip-rme-toolmapping control script;
  keep real print files gated even when the stale UI file was opted out.
- Serialize review creation and ignore prior-file lifecycle events so delayed
  Continuous Print callbacks cannot duplicate a review, release the next job's
  hold, or inject a stale pause/resume/cancel into the new print.
- Confirm manual web Pause actions while preserving immediate automatic/API
  safety pauses, Continuous Print user-interaction pauses, and normal Resume.
- Add startup-transition/concurrency regressions, browser confirmation tests,
  and a check using real OctoPrint 1.11.8 file objects and local storage.
- Use the accompanying firmware for empty-tool INDX startup resume and printer
  LCD pause confirmation. No physical printer was moved or flashed in testing.

## 0.1.0b141 — 2026-10-21

- Synchronize tool mapping and fallback/SpoolJoin review with capable printer
  firmware. Confirming on either screen closes the other; the host validates
  materials, fallback chains and the exact review revision before continuing.
- Keep the same review open across nested filament dialogs and delayed job
  events. Reject stale browser submissions and never auto-accept a shared review.
- Retain host-only review on older firmware without the native review capability.
- Reconstruct collision recovery prompts from firmware dialog status, including
  reconnects, without bypassing the printer's inspection and recovery safeguards.
- Validate with host and browser regression suites. Physical collision recovery
  and printer LCD operation still require supervised hardware validation.

## 0.1.0b140 — 2026-10-21

- Install fastest-first AUTO baud handling during implementation initialization,
  before OctoPrint starts startup autoconnect. The previous on_startup callback
  ran after autoconnect and could leave the first connection at 115200.
- For a previously confirmed RME printer with fastest-first enabled, restore
  and persist AUTO before startup autoconnect so a saved 115200 preference does
  not bypass detection. Probe 1,000,000 baud first unless blocklisted, then fall
  back through available lower rates using OctoPrint's normal handshake.
- Preserve opt-out and non-serial connections. Do not disconnect an active
  connection or override an explicit manual connection during the running host.
- Add startup-order regressions and execute the real OctoPrint 1.11.8 server
  autoconnect method. Verify both its actual baud parameter and config.yaml
  persistence, not just the dropdown or candidate-list helper.
- No firmware update is required. USB CDC's selected baud is not a measured
  throughput guarantee; physical connection testing remains pending.

## 0.1.0b139 — 2026-10-21

- Persist a separate, fsynced flash receipt before requesting a plugin update.
  After reconnect, recover a leftover candidate even when both USB cleanup
  markers are absent. Require the same printer UUID, a changed application
  matching the exact target SHA/size, and the original candidate SHA/size.
- Require the new firmware's guarded UNSTAGE capability: it compares candidate
  identity under its storage latch before deleting the reserved update files.
  Never hide a real candidate or delete a replacement based on stale UI data.
- Receipt failure prevents flashing. Print activity, unsupported firmware,
  malformed receipts, wrong printers, unchanged applications and failed cleanup
  preserve the candidate; cleanup failures retain their receipt for retry.
- Existing orphaned candidates created before receipts existed still require
  one explicit Unstage action. Merely matching the installed version is not
  safe authorization to delete an intentionally staged image.
- Update to the accompanying October 21 in-place firmware assets for guarded
  recovery. Same-version reinstalls with unchanged application bytes require
  explicit Unstage if printer-side cleanup markers are lost.
- Hardware USB/bootloader validation remains pending; host tests are not proof
  that every drive persists handoff markers across reset.

## 0.1.0b138 — 2026-10-21

- Add printer-synchronized material-aware chamber cooling and print/post-print
  filtration switches. Older firmware leaves unsupported controls disabled.
- Inspect the complete streamed-job material list before printing. Unknown or
  forbidden materials suppress normal chamber cooling for the whole job. Known
  PLA/PETG/TPU may cool only when firmware fan controls already enable the fans.
- Send job permission after the serial lifecycle reset, before sliced motion;
  missing metadata fails closed. Independent filtration and emergency thermal
  protection remain active. No new periodic polling or unbounded event history.
- Browser regressions cover actual settings bindings, unsupported telemetry,
  locks/disconnects; production-code firmware simulations cover disabled fans,
  mixed materials, sticky restrictions, filtration routing and safety overrides.
- Physical fan/hardware validation remains pending; do not treat host simulation
  as proof against every possible printer fault.

## 0.1.0b137 — 2026-10-20

- Fix the 0.1.0b136 startup/settings failure on OctoPrint 1.11: that host keeps
  default baud rates inside its candidate function and exports no
  `STANDARD_BAUDRATES` constant. Do not require the newer-host constant.
- Fall back to OctoPrint's native candidate function if the optional high-speed
  policy fails, keeping the settings and connection APIs usable.
- Add regressions for the missing constant and injected adapter failures, plus
  real-OctoPrint connection API tests. Verify `/api/settings` returns HTTP 200
  on an isolated OctoPrint 1.11.8 server with the fixed plugin enabled.

## 0.1.0b136 — 2026-10-19

- Add 1,000,000 baud to OctoPrint's connection choices and order AUTO probes
  fastest first, preserving configured blocklists and handshake fallback.
- After an RME session is confirmed, migrate the saved connection baud to AUTO
  once for the next connection. Never disconnect or change an active link;
  later explicit fixed-rate preferences remain respected. Firmware-update
  reconnects also use AUTO when that is the saved preference.
- Support both legacy OctoPrint serial settings and the newer serial connector.
  The policy can be disabled in RME settings. USB CDC's selected baud is not a
  measured throughput guarantee.

## 0.1.0b135 — 2026-10-19

- Recover missed printer-side pause notifications from precise firmware pause
  snapshots, including a host stuck waiting in Pausing. Keep Pausing distinct
  from a completed pause and never bypass firmware recovery dialogs.
- Send recovery queries and controls outside the blocked job FIFO without
  consuming numbered job lines. Preserve the original pause reason.
- Let RME firmware own pause/resume/cancel parking and extrusion. Suppress
  competing host macros, including the post-cancel retract which caused the
  reported INDX `E move without tool` crash.
- Companion firmware retains queued job moves through pause/restoration,
  keeps recovery reception live at full capacity, and safely rejects
  tool-less extrusion G-code. Physical printer validation remains pending.

## 0.1.0b134 — 2026-10-19

- Order public snapshots across HTTP command replies and WebSocket updates.
  A late queued snapshot can no longer rewind completed downloads to 0% or
  discard a newer completion waiting for the next browser animation frame.
  Snapshot ordering resets correctly after an OctoPrint process restart.
- Show GitHub-to-Pi firmware download progress in the RME transfer indicator;
  downloaded/error states do not leave it active.
- Retain b133's firmware-status refresh and selected-baud reconnect fixes.

## 0.1.0b133 — 2026-10-19

- Refresh staged-firmware truth while idle after reconnect, rate-limited to
  thirty seconds while a candidate remains reported, and add a manual
  “Refresh printer status” button. Never infer successful cleanup from the
  running version or hide a candidate that the printer still reports.
- Preserve the active connection's selected baud rate across an explicit
  firmware-update reconnect instead of silently using OctoPrint's saved
  default. USB port discovery remains automatic after re-enumeration.
- Companion INDX/XL firmware retries lost sensor verification replies and
  bounds required-sensor bootstrap recovery. It does not bypass hash matching
  or sensor readiness. Companion firmware also retries transient USB cleanup
  failures instead of abandoning cleanup after the first check.

## 0.1.0b132 — 2026-10-18

- Add a confirmed “Delete all Pi copies” action for the firmware BBF list.
  Only the explicitly confirmed filenames in RME's Pi firmware storage are
  deleted; printer staging and installed firmware are untouched. Validate all
  targets before deletion and block prints, transfers, queued flashes and
  release downloads. Reject traversal, symlinks and directories.
- Companion firmware corrects staging cleanup after reboot: retained bootloader
  handoff RAM no longer counts as a request armed by the new application boot.
  A newly armed request remains protected until reset.

## 0.1.0b130 — 2026-10-18

- Treat the new firmware `M976 I` Auto PA diagnostics as read-only inspection,
  not the start of a calibration workflow. Queries also leave an existing
  calibration workflow intact.
- Matching firmware reports last-attempt failure reasons and measurements,
  plus an idle INDX flash-cache eligibility check (`M976 I L0 S240`).
  Attempt history is RAM-only; accepted INDX cache records survive reboot.

## 0.1.0b129 — 2026-10-18

- Include loadcell runout in recovery-action queries and retain its physical
  cause during intervening parking/tool-change/heating messages. Matching
  firmware enables the confirmation on INDX without a discrete extruder
  filament sensor, aligns Continue/Unload/Abort with the handler, and
  reannounces the fault only after its prompt is actionable.
- Verify that the parent's recovery-completion event clears the host actions.
  Validation: 303 Python tests (four skipped) and twelve JavaScript UI suites.
  Install the matching updated firmware for the INDX confirmation fix.

## 0.1.0b128 — 2026-10-17

- Fix a reproduced multi-second Settings-opening stall in the restored
  OctoPrint 1.11.8/SpoolManager 1.7.8 setup. Settings refreshes printer profiles;
  an unchanged mapped profile used to notify every subscriber again, triggering
  a sidebar rebuild and repeated shared Quill-editor updates for read-only
  spools. Suppress only identical complete profile values. Real profile edits
  and explicit notifications still propagate; do not override another plugin's
  custom comparer, and preserve native behavior if serialization fails.
- Verify the integrated asset in a real isolated OctoPrint server using the
  backup's 23-spool database, saved RME state and UI Customizer/Cyborg settings,
  plus the active plugins with Settings-opening hooks. At 4x CPU throttling,
  the worst event-loop gap fell from 5,912 ms to 563 ms, with no injected
  workaround. No stored credentials or printer connections were restored.
- Extend Chromium tooling to profile the actual modal manager, real Settings
  hooks and local request timings. Add regressions for unchanged mapped
  profiles, real tool/offset/envelope/speed edits, explicit notifications,
  duplicate installation and serialization fallback. 303 Python tests (four
  skipped) and all twelve JavaScript suites pass.

## 0.1.0b127 — 2026-10-17

- Profile the populated UI in real headless Chromium using OctoPrint's jQuery,
  Knockout and PNotify. Add searchable, paged filament choices instead of
  mounting the entire inventory for every tool. In the 1,000-spool/eight-tool
  fixture, the DOM shrinks from about 24,800 to 1,400 elements. Under 4x CPU
  throttling, 60 updates take 148 ms instead of 1,443 ms in JavaScript; no long
  tasks occur in the fixed measured window. See docs/ui-performance.md for
  methodology, limits and reproduction. The installed-site freeze still
  requires a live browser capture to conclusively diagnose.
- Resolve loaded-material labels through all eight assigned profiles, not only
  the seven menu presets. Restore exact alias metadata from cached inventory
  when upgrading an older state. This fixes the eighth PLA spool being shown
  as Unassigned without changing the printer's material or provider selection.
- Stop unchanged inventory snapshots from invalidating every tool's spool
  choices on routine telemetry or provider-status updates. A regression with
  eight tools and 1,000 spools previously triggered 800 unnecessary list
  updates for 100 polls; it now triggers none, while real inventory edits
  still refresh all eight tools. All eleven JavaScript suites pass. This is
  a reproduced source of UI load, not yet a confirmed fix for the reported
  continuous freeze on the installed browser.
- Reuse action-required notices when only event IDs/timestamps change, disable
  their animation, escape printer text, and make sidebar decoration idempotent.

## 0.1.0b126 — 2026-10-17

- Add Stop and disconnect recovery for stalled transfers, retaining the source
  and durable partial. Keep transmission locked until reboot/reconnect evidence;
  late worker cleanup cannot clear that lock. Cancel now also handles canceling
  and queued firmware transfers consistently.
- Put transfer recovery at the top of RME and in its top-bar menu. Keep Resume
  and Discard next to firmware errors, enabled only after safe reconnection.
- Separate the UI: Control for live print adjustments, RME for filament/files/
  firmware operations, Settings for saved defaults. Remove duplicate operational
  panels from Settings and keep file lists lazy-loaded on the RME page.
- Coalesce pending WebSocket snapshots to the latest state per browser frame
  and limit firmware progress broadcasts to twice per second; explicit command
  responses remain immediate. Real-browser performance still needs confirmation.
- Validation: 303 Python tests (four skipped) and eleven JavaScript suites,
  including full workspace/Settings bindings, recovery controls and a 100-frame
  state burst. The original on-printer upload failure remains undiagnosed.
- Avoid forcing a complete temperature-graph redraw on unrelated RME state
  updates. Native temperature samples retain their usual plot updates, and
  head changes still redraw. The reported Settings-opening delay needs an
  installed-browser timing check; this is not a confirmed complete fix.

## 0.1.0b125 — 2026-10-17

- Saving a native SpoolManager New Spool opened from an RME machine slot now
  assigns the saved spool to that slot and synchronizes the machine. Refresh
  both inventories immediately, without reloading the browser. Retain all native
  editor metadata, and retry failed assignments without creating duplicate spools.
- Preserve unsaved mapping selections when background loadout/provider updates
  rebuild the slot cards. Inventory refreshes no longer wait behind firmware
  synchronization or an active print.
- Assign an eighth distinct spool through per-tool ad-hoc storage rather than
  dropping its assignment when the seven shared presets are full. Companion
  firmware preserves loaded profiles before a shared catalog slot is reused.
- Validation: 302 Python tests (four skipped) and all ten JavaScript UI suites
  pass. Physical spool creation/assignment still requires an installed-system check.

## 0.1.0b124 — 2026-10-17

- Recognize Orca @Object/@Objectstop bookkeeping while detecting the final
  bed move. Delayed OctoPod completion notifications reuse the captured frame
  independently of the latest printer state, respecting configured delay.
- Route operator bed/nozzle targets, print fan, speed and flow overrides through
  the live control service on matching firmware. Never reorder file commands.
- Validate embedded BBF version, machine identity and application checksum at
  browser upload, printer staging and flash. Renaming a cross-built image does
  not bypass the upstream support matrix; unknown candidates require restaging.

- Filter firmware updates and downloads by verified upstream machine/version
  support, not filenames: 6.9.2 is INDX-only and 6.10.3 is XL-only. Older
  supported release lines remain eligible; unknown combinations are hidden.
- Hide unknown/unreported pause-reason banners without discarding diagnostics.
- Operator/API chamber targets use the non-motion RME service when firmware
  advertises live_chamber=1. Sliced M141 commands retain their normal order.

- Validation: 299 Python tests and all nine UI suites passed. The snapshot
  adapter also passed an integration check against current upstream OctoPod
  notification code. Physical camera/control timing still requires testing.

## 0.1.0b123 — 2026-10-10

- Hide pause banners after resume and clear them at job completion. Reject
  routine tool-change/heating/probing text as pause evidence; preserve real
  faults and log the reported pause cause.
- Reduce periodic control polling to 10 seconds and coalesce progress frames:
  changed estimates every 5 seconds, identical estimates every 20 seconds,
  with pause-state changes exempt from the rate limit. Skip control polling during startup and
  recovery; explicit user-control refreshes remain immediate.
- Validation: 287 Python tests (four skipped) and all nine UI suites passed.
  Reduced traffic is not a confirmed fix for intermittent motion stalls;
  physical serial-print validation remains necessary.

## 0.1.0b122 — 2026-10-08

- Discover numbered firmware rebuilds on the maintained release lines without
  replacing existing release tags or weakening checksum verification.

- Validation: 284 Python tests (four skipped) and all nine JavaScript suites
  passed. Camera timing and printer recovery still need hardware confirmation.

- Show captured pause reasons above OctoPrint's main progress bar and in the
  RME tab. Retain the last pause for this job; distinguish missing reasons
  from explicit firmware faults without inventing a cause.

- Arm the OctoPod completion-image bridge before end G-code is queued, so an
  early FINISHING notification waits for the pre-bed-lowering capture. Keep
  file tags on the injected barrier and permit capture during FINISHING.
- Camera requests and notification waits are bounded; cancel/disconnect
  releases waiters and prevents late frames from leaking into another job.

## 0.1.0b121 — 2026-10-04

- Preserve unchanged state objects and list rows across live updates, avoiding
  repeated Knockout rebuilds of USB files and spool inventory inside Settings.
- Render USB storage, printer settings, and firmware files/flashing controls
  only when explicitly expanded. Auto PA and manual firmware sync stay visible.
- Synthetic 300-file DOM regression: five unchanged updates dropped from
  578 ms to 2–3 ms locally. This is not an end-to-end OctoPrint latency guarantee.

- Add Settings “Sync now” using the current machine variant immediately, even
  before Settings is saved; manual checks bypass the six-hour automatic interval.
- Reuse Software Update's saved GitHub token server-side for release API calls;
  never send it to download CDN redirects or expose it to the browser.
- Validation: 277 Python tests (four skipped), nine JavaScript suites passed.
  Target-browser Settings latency and authenticated live sync still need
  confirmation on the installed OctoPrint instance.

## 0.1.0b120 — 2026-10-04

- Add the printer-backed Off/Auto/On Auto PA selector to OctoPrint Settings.
- Stop full configuration refreshes and USB scans merely from opening Settings;
  retain live tune polling and explicit refresh controls.
- Integrate per-print, ordered SpoolJoin fallback selection into tool review.
  Rank compatible loaded spools by RGB color distance; reject duplicate/shared
  destinations and reset chains on every confirmation, including no fallbacks.
- Jobs uploaded less than 24 hours ago with valid selected material/color
  matches open directly at fallback review. Primary tools remain editable.
  Fallback review always requires confirmation on supported printers and
  never expires into an automatic print start.
- Validation: 275 Python tests (four skipped), eight UI suites. Physical
  takeover and browser latency still require testing on the target setup.

- Add automatic idle-time GitHub firmware release discovery and exact printer
  variant selection, with both maintained firmware lines available in the UI.
- Compare release application hashes with freshly reported running-firmware
  identity; never substitute a staged candidate or a version string.
- Add administrator-confirmed, bounded BBF downloads with SHA-256 verification
  and atomic Pi storage, followed by the existing explicit flash workflow.
- Older firmware/releases without identity metadata remain visibly unknown.
- Companion 6.9.0/6.10.1 firmware prepares SpoolJoin backups for offset and
  Auto PA calibration, reusing valid PA caches in Auto mode. Configure chains
  before sending the job's calibration commands; no plugin rewrite is needed.


## 0.1.0b119 — 2026-10-04

- Automatically detect a final absolute Z-only bed drop of at least 10 mm
  after extrusion, heater shutdown and P0 parking in local text jobs. Insert
  the capture barrier at its exact file position without editing the file or
  requiring a manual marker. Ambiguous sequences retain existing behavior.
- Add host-only `@RME SNAPSHOT` after end-G-code M400 and before final bed
  lowering. Keep its image for OctoPod's actual completion notification.
- Bound the capture barrier to four seconds; clear cached images on new jobs,
  cancellation/disconnect, and expire them after ten minutes. Fall back safely
  if OctoPod or its camera is unavailable. Explicit markers remain an optional
  fallback for custom sequences; b118 did not include this feature.
- Validation: 262 Python tests ran, four skipped; supervised camera and
  bed-move validation on the installed OctoPrint/OctoPod versions remains required.

## 0.1.0b118 — 2026-10-04

- Analyze local text print files at preflight and supply their extrusion XY
  bounds through the new firmware `@RME MESH SET` interface before G29 P1.
- Include every tool, skirt/brim, wipe tower and conservative I/J arc bounds;
  exclude travel and stationary purge. Retain the native mesh safety margin.
- Capability-gate the feature and preserve slicer behavior for explicitly sized
  probes, unsupported geometry, remote/binary files and bounded-analysis failures.
- Companion firmware fixes the INDX no-tool homing crash, retains valid Auto PA
  flash records during unsuccessful forced retries, and scales multi-tool dock
  cooling by calibration temperature while preserving single-tool fan state.
- Automated tests are not physical printer validation.

## 0.1.0b117 — 2026-09-24

- Restore pending tool-mapping review after browser reconnect and after initial
  UI binding. Keep a dedicated review button in the RME dropdown.

## 0.1.0b116 — 2026-09-23

- Complete printer-to-SpoolManager selection reads even when every slot already
  matches, including empty slots. Disconnected requests no longer leave a busy
  status behind; provider failures end the read with a failure status.

## 0.1.0b115 — 2026-09-23

- Stop repeated filament-sync writes when the printer's shared RGB palette
  label differs from a spool's color/display name. RGB and manufacturer
  differences still trigger correction; provider color labels are preserved.

## 0.1.0b114 — 2026-09-21

- Give LCD switching immediate pending feedback with failure/timeout rollback.
- Treat zero host remaining time before 100% completion as unknown, rather than
  sending a false finishes-now estimate to the printer.

- Expose current-print LCD, chamber and status brightness directly in Control
  instead of a collapsed section. Keep lighting controls usable when a long
  command delays telemetry; transfer and printer-lock protections remain.

## 0.1.0b113 — 2026-09-20

- Fix the tool-mapping dialog being clipped above the viewport by preventing
  OctoPrint's modal manager from adding a second centering offset. Keep the
  dialog viewport-bounded and scrollable.

## 0.1.0b112 — 2026-09-20

- Prevent priority progress frames during OctoPrint Starting and other transitional
  states, with a second check at the queue boundary. This protects M110 N0 from
  being displaced and avoids the repeated Resend: 1 startup failure.
- Includes b111 filament sync controls and the centered optional tool-map dialog.

## 0.1.0b111 — 2026-09-20

- Keep pre-print tool remapping separate in a centered, scrollable modal. No
  automatic opening when saved defaults are configured instead of a prompt.

- Add Apply filament mapping to printer and Use printer filament mapping directly
  to the RME integration panel on SpoolManager's page. Show pending sync there;
  completing filament sync no longer requires the navbar. This is separate from
  slicer tool remapping and does not start a print.

## 0.1.0b110 — 2026-09-20

- Review print tool mapping inline in the RME tab instead of a persistent
  top-of-screen popup. The navbar links to the editor instead of applying defaults.
- Move graphical spool mapping into the same page, with Save and apply actions
  for spool assignments and print tool mapping. Print continuation stays explicit.

- Remove the Dashboard RME gauge when disconnected or when the connected printer
  is not RME-compatible; restore native fan placement when the gauge is removed.
- Use native Dashboard gauge spacing instead of extra flex layout/padding so
  the RME gauge follows the same vertical grid alignment as neighboring gauges.
- Add connection, reconnect, printer-switch and grid-placement UI regressions.

## 0.1.0b109 — 2026-09-20

- Add a firmware-capability-gated Auto PA Off / Auto / On selector in Control.
  The setting is saved by the printer and synchronized through RME tune state.
  Off skips automatic commands, Auto uses valid cache entries, and On always
  calibrates. A change does not interrupt an ongoing calibration.

- Do not open a calibration workflow for mode selection. Close the workflow
  when firmware skips calibration or reuses an entirely cached batch.
- Companion firmware: refreshed 6.9.0-RME / 6.10.1-RME. TPU hardware
  validation remains required; this release does not certify jam-free feeding.

## 0.1.0b108 — 2026-09-19

- Send OctoPrint's live completion and remaining-time estimate via the
  capability-gated RME PROGRESS service during local streamed jobs. Unknown
  stays unknown, pauses are explicit, and only one update is outstanding.
  Firmware gives this estimate precedence over M73/M117 without reapplying
  speed scaling. This synchronizes estimates; it does not make them exact.

- Use binary On/Off during serial or local printing; retain timed On/Locked/Off
  only while idle. Navbar and Control share immediate pending feedback, roll
  back on API failure, and reconcile with firmware telemetry (5-second bound).
- Route lighting and confirmation queries through the reserved RME service
  path instead of waiting behind printing moves; remove motion-tune throttling
  for discrete lighting clicks. Transfer/recovery/lock guards remain.
- Bundle the clearly named RME OctoPod Lighting Bridge with the octolightHA
  discovery/API contract. It delegates to RME, never GPIO/Home Assistant;
  it declines loading if the real OctoLight HA package is installed.
- Requires matching firmware for print overrides independent of idle/door
  activity. Hardware and iOS integration validation remain pending.

## 0.1.0b107 — 2026-09-18

- Handle printer-confirmed RME Reprint requests through OctoPrint's normal
  full-start/preflight path. Only the same completed local file is eligible;
  changed files, active jobs, transfers, locks and reconnects reject retries.
- Coalesce repeated requests and report restart/refusal to connected web UIs.
  Requires firmware with the bed-clear confirmation and rme_retry action.

- Keep navbar and Control lighting overrides usable during long print commands
  even when a status snapshot is delayed; preserve transfer/recovery/lock guards.
- Show the last firmware-reported light mode and label stale navbar status.
  Navbar accessibility pressed state now follows On/Off rather than Locked.
- Requires the firmware print-stream wakeup fix to prevent streamed moves from
  immediately undoing light Off.

## 0.1.0b106 — 2026-09-17

- Correct Dashboard maximum height from the selected file's validated slicer
  metadata, with layer-comment fallback. Reject impossible heights and reset
  on file changes; leave print-time/ETA metadata and G-code untouched.
- Verify the reported FSR test file's 92 mm height and add UI regression tests
  for corrupt native metadata, late updates, file changes and time isolation.
- Finish standalone Auto PA workflows on terminal calibration results without
  prematurely closing batch calibration. Expire status-only heating snapshots
  that have no corresponding workflow-close event.
- Validate with 214 Python tests and browser/UI regression checks.

## 0.1.0b105 — 2026-09-17

- Center the firmware RME icon horizontally and vertically inside the Dashboard
  gauge. Place active progress beneath it and remove the idle placeholder dash.
- Add regression assertions for icon centering and idle presentation.

## 0.1.0b104 — 2026-09-17

- Replace the Dashboard RME wordmark with the firmware's RME host icon.
- Position the persistent RME gauge beside Fan Speed in the same heater grid,
  matching the native gauge dimensions, arc geometry, colors and text styling.
- Show workflow percentage inside the gauge, with a status label below and
  detailed workflow text in its tooltip. Unknown progress pulses instead of
  displaying a fabricated percentage.
- Preserve the default-on settings toggle and native print/time gauges.
- Verify icon geometry, placement, progress and toggle behavior in DOM tests.
  FSR maximum-height and mode-aware ETA issues remain outstanding.

## 0.1.0b103 — 2026-09-17

- Add a persistent, independent Dashboard RME progress circle with a centered
  RME wordmark and Ready/Disconnected status. A default-on Dashboard setting
  allows hiding it. Native Dashboard print progress and time gauges stay intact.
- Display the readable INDX head as soon as its temperature arrives, without
  waiting for the session selection to catch up. Heater writes still require
  the authoritative selection to agree; parking clears the display promptly.
- Keep routine mid-print filtration out of foreground workflow progress while
  retaining post-print filtration and actionable errors.
- Add regression coverage for these transitions and Dashboard toggle behavior.
- FSR maximum-height and Normal/Stealth ETA investigation remain outstanding.

## 0.1.0b102 — 2026-09-16

- Restore Temperature control rows by preserving the native Knockout script
  template as text rather than passing table-cell markup through jQuery.
- Centre Dashboard gauges using the displayed INDX tool count, and constrain
  gauge contents to their grid tracks so chamber controls remain in frame.
- Reject empty file-selection entries safely during thumbnail initialization.
- Exercise the real RME constructor in Temperature DOM regression tests,
  including unloaded preheat controls and Dashboard layout calculations.
  Automated tests pass; live themed-browser confirmation remains required.

## 0.1.0b101 — 2026-09-16

- Keep one INDX tool entry in Temperature and Dashboard, showing the mounted
  tool's temperature or an explicit Unloaded state. Cover OctoPrint's native
  Temperature tab container as well as customized layouts.
- Limit the INDX temperature graph and legend to one tool plus bed and chamber;
  preserve the full physical telemetry array and history internally.
- Retain bed/chamber preheat controls when unloaded and prevent heating parked
  tools. Refresh the plotted selection on tool-state changes.
- Place the first-layer object preview above the native Cancel Object list.
  Preserve both plugins' bindings and hide the redundant overview tab/list when
  integrated; retain the standalone fallback if Cancel Object is unavailable.
- Add DOM coverage for unload/tool-change/preheat transitions and the embedded
  object preview. Hardware/browser confirmation remains required.

## 0.1.0b100 — 2026-09-16

- Resolve printer-side spool aliases against the full provider inventory, not
  only the seven published presets. Ambiguous identities are never guessed.
- Read printer assignments on reconnect even when a provider-sync prompt exists.
- Import printer selections without writing stale assignments back during a
  multi-tool snapshot. Internal spool identifiers remain unchanged.
- Display material and color swatches rather than internal profile suffixes in
  RME loaded-filament and spool mapping labels.
- Automated Python and mapping UI tests cover these changes; live printer and
  SpoolManager confirmation remains required.

## 0.1.0b99 — 2026-09-16

- Fix INDX identification for firmware reporting eight physical hotend slots.
- Temperature and Dashboard now show only the mounted, readable INDX tool,
  plus bed and chamber; parked tools cannot receive temperature requests.
- Send mounted-head temperature requests without a logical tool index, avoiding
  tool-map redirection. Chamber controls send M141 even with legacy profiles.
- INDX profile synchronization enables bed and chamber heater controls.
- Retain all eight internal telemetry slots without adding polling or changing
  firmware bed targets. Added DOM regression tests for both temperature displays.

## 0.1.0b98 — 2026-09-16

- Separate firmware-authoritative LCD Off/On slider in Control/RME.
- Individual current-print LCD/chamber/status brightness controls, leaving
  other channels and saved profiles unchanged.
- Brightness sliders for persistent four-state profiles in Settings.
- Capability-gated using new TUNE fields; no additional polling.
- 208 Python tests (four skipped), DOM interactions and temperature regressions
  pass. Requires firmware lighting follow-up; hardware validation pending.

## 0.1.0b97 — 2026-09-16

- Graphical tool and spool mapping cards with color swatches, explicit routing,
  selected state, keyboard-accessible buttons and same-material choices.
- Suggest unique physical tools using slicer material requirements first and
  minimum total RGB color distance second. Suggestions are operator-reviewed.
- Support staged graphical spool mapping with all three inventory providers;
  validate the entire batch before changing provider selections.
- Recheck print material compatibility on Apply, defaults and timeout. Missing
  metadata has no recommendation; nonidentity remapping is blocked, including
  timeout with an existing remap. Identity/default continuation retains the
  filament validator. Specialty names remain distinct.
- No firmware changes or extra serial polling. Bounded metadata reads and
  assignment search. Live printer/browser validation remains pending.
- Validated with 206 Python tests (four skipped), graphical mapping DOM
  interaction tests, passive-temperature regression tests and JS syntax checks.

## 0.1.0b96 — 2026-09-16

- INDX Temperature rows show “Parked / unavailable” for tools without a
  temperature reading, rather than -1°C. This does not mean filament unloaded.
- Hide unavailable-tool target controls and reject positive target changes
  from Temperature presets/autosend for those tools. Global Off still works.
- Omit unavailable INDX tool samples/targets from the temperature graph.
  Keep all eight logical tools, offsets and raw firmware telemetry unchanged;
  other printer types retain normal temperature behavior.
- Validated with 198 Python tests (four skipped), Node regression tests and
  JavaScript syntax checks. Live browser/tool-change validation is pending.

## 0.1.0b95 — 2026-09-16

- Add print-time Control tab light Off/On/Locked selector, speed, physical-tool
  flow, and stealth controls with firmware-authoritative state.
- Show live tool mapping in Control and RME, matching firmware Tune.
- Capability-gate controls with `tune=1`; preserve older firmware behavior.
- Bound polling to one outstanding snapshot, throttle changes, and retain
  transfer/recovery and printer-lock guards. Expired snapshots disable edits.
- Validated with 198 tests (four skipped) and JavaScript syntax checks.
  Requires the matching updated 6.10.1-RME firmware for the new controls.
  Physical two-screen checks and a long-print memory soak remain outstanding.

## 0.1.0b94 — 2026-09-15

- Suppress expected OctoPrint connection/autodetection, communication timeout,
  and idle-reset notifications during RME's bounded firmware-reboot recovery.
- Keep backend events and logs intact; retain connection-state updates, real
  firmware faults, and normal errors outside the reboot window. Uploading alone
  does not silence errors, and timeout/manual-reconnect status remains visible.
- Add regression tests for scoped suppression, lifecycle passthrough, and
  recovery-window expiration.

## 0.1.0b93 — 2026-09-15

- Stop spool resynchronization popup floods and automatic mapping-page opens;
  show pending changes inline and leave reconciliation under user control.
- Deduplicate repeated multi-tool provider prompts without dropping real changes.
- Add both filament sync directions and firmware update controls to the RME tab,
  accessible without opening Settings. Do not add controls to Dashboard.
- Share firmware controls between Settings and the RME tab, preserving transfer
  and flash safeguards. Validate with 188 passing tests and JavaScript checks.

## 0.1.0b92 — 2026-09-15

- Add an Object overview tab with first-layer extrusion paths on the slicer's
  bed outline. Select a part visually and confirm cancellation through the
  installed Cancel Object plugin; preserve one selection per object label.
- Support linear paths and relative-center XY arcs in labeled Orca/Prusa text
  G-code, with explicit warnings for unsupported arcs or preview limits.
- Limit Cancel Object's top-bar label width and retain the full name on hover.
- Improve tool mapping with physical-tool/material labels and responsive sizing.
- Add RME SpoolJoin query, append-fallback and reset controls with capability
  detection and firmware validation.
- Leave OctoPrint and Dashboard time/height metadata untouched; do not ship
  the experimental metadata display overrides.

## 0.1.0b91 — 2026-09-15

- Automatically reopen expired RME sessions when automatic sessions are enabled,
  including during printing and paused jobs. This restores the firmware's RME
  icon and event subscriptions instead of querying an expired lease forever.
- Preserve query-only mode when automatic sessions are disabled, and preserve
  file-transfer, firmware-upload, and recovery transport isolation.
- Add regression coverage for print-time recovery and transport ownership.

## 0.1.0b90 — 2026-09-14

- Handle live G427 and tool-offset wizard emissions from the updated RME
  6.9.0 firmware (3da41c1575), displaying calibration phases and progress.
- Normalize success into completion so the progress display closes, and
  request firmware recovery actions on failure and interactive wizard phases.
- Validate with 183 passing tests and JavaScript syntax checks.

## 0.1.0b89 — 2026-09-14

- Handle the M976 batch failure diagnostic as normal cancellation when an
  explicit calibration Abort was observed, instead of a firmware-error popup.
  Preserve genuine failures and never continue the print after this abort.
- Verify INDX offset-calibration dialog routing against RME 6.9.0 firmware
  revision 11d358b3a3 and add regression coverage for its recovery actions.
- Printer-screen aborts without an explicit abort report remain indistinguishable
  from failures and still require firmware support.
- Validate with 182 passing tests and JavaScript syntax checks.

## 0.1.0b88 — 2026-09-14

- Support RME 6.9.0 INDX tool detection, dock selection, tool-change and
  calibration dialogs, including firmware-provided recovery actions.
- Offer guarded, zero-based dock selection from the RME tab and navbar, even
  when the firmware reports no ordinary prompt buttons.
- Reconcile active tools after picks and parking, including without an event
  lease, and handle the new INDX tool-change workflow name.
- Prevent the no-active-extruder sentinel from incorrectly blacklisting T0
  after parking INDX/XL tools; retain actual invalid-tool errors.
- Defer startup configuration snapshots during transfers instead of returning
  HTTP 409, and retry refreshes that race with transfer startup.
- Validate with 180 passing tests and JavaScript syntax checks.

## 0.1.0b87 — 2026-09-14

- Make SpoolManager sidebar labels open the native selector for their tool and
  highlight the active physical tool, retaining native edit/deselect controls.
- Keep filament integration panels within the viewport with vertical scrolling
  and keyboard-accessible scroll regions.
- Fit mapping tables to the available width, use a compact tool-number column,
  and stack labeled fields on smaller screens for all providers.
- Close the RME mapping dialog before opening native provider selectors so the
  picker receives focus. Locate SpoolManager through its overview if its sidebar
  binding is unavailable.

## 0.1.0b86 — 2026-09-14

- Read the firmware's live `RME_SESSION active_tool` value, including `none`,
  and refresh it after tool workflows so printer-side parking clears the icon.
  Retain transmitted P0 tracking for older INDX/XL firmware.
- Clear stale chamber-light state on connection and request fresh lighting
  snapshots during discovery and startup reconciliation.
- Correct automatic OctoPrint shared-nozzle configuration for MMU versus
  INDX and XL toolchangers.
- Add Defer recovery for interrupted uploads: preserve resume data without
  contacting missing USB storage, stop automatic recovery probes, and dismiss
  the interrupted-upload progress display after the transfer has stopped.
- Validate with 173 passing tests and JavaScript syntax checks.

## 0.1.0b85 — 2026-08-21

- Use the firmware-reported live chamber brightness as the authoritative
  navbar light state. Chamber lighting activated externally now updates the
  icon in both Active and Idle modes and remains switchable off from OctoPrint.
- Continue displaying the physical chamber-light state while disabling and
  graying its control whenever printing, an RME transfer, or transport recovery
  owns the printer connection.

## 0.1.0b84 — 2026-08-21

- Complete the chamber-light button timing behavior: a second press within two
  seconds latches Active lighting, while a later press turns temporary Active
  lighting off.
- Disable and gray an inactive chamber-light button while a print, RME file or
  firmware transfer, or transport recovery blocks manual lighting commands.
  An already active temporary or latched light remains available so the user
  can always turn it off.

## 0.1.0b83 — 2026-08-21

- Add a dedicated chamber-light navbar control for the current RME lighting
  protocol. A single press temporarily wakes the configured Active lighting,
  a second press within two seconds enables the session-scoped firmware hold,
  and a press while held releases it. Off, temporary, and latched states use
  distinct outline, illuminated, and lock-badged icons.
- Reconcile machine topology, loaded filament slots, and active dialogs after
  every OctoPrint connection. This corrects the provisional T0 state produced
  when OctoPrint connects while an MMU is still initializing, including normal
  reboot connections as well as firmware-update reconnects.
- Route firmware dialog queries and recovery responses through RME's
  out-of-band service path so a blocking MMU or filament command cannot hide
  the actions needed to resolve its own failure. All actionable firmware
  error/wait workflows now appear in the top-bar menu with a persistent
  OctoPrint notification listing the firmware-provided choices.

## 0.1.0b82 — 2026-08-19

- Remove the duplicate plugin-owned spool dropdown from SpoolManager and
  Spoolman mapping rows. External integrations now expose only their native
  Select spool action and Create new, while still showing the current
  assignment.
- Keep the complete material-aware dropdown and staged Apply workflow only for
  RME's internal spool inventory, where no native provider selector exists.

## 0.1.0b81 — 2026-08-19

- Show automatic M976 pressure-advance calibration in the normal OctoPrint
  progress area, retaining its nested heating, probing, and MMU phases until
  the firmware reports that the calibration batch has finished.
- Keep the active-tool indicator synchronized across streamed and
  firmware-originated tool changes, and clear it immediately when the MMU
  unloads or an XL/INDX toolchanger reports its parked no-tool state.
- Return successful MMU, INDX, and XL print lifecycles to an idle/no-tool UI
  state even if the final firmware workflow record races OctoPrint's print-done
  event.

## 0.1.0b77 — 2026-08-18

- Preserve slicer-authored M976 commands byte-for-byte and fix the underlying
  filament state instead: provider assignments now persist the authoritative
  base material in the same M865 transaction that loads each custom profile.
  This prevents current firmware from reporting an alias in both S and P and
  rejecting a valid PETG/PLA pressure-advance batch.

## 0.1.0b76 — 2026-08-18

- Broadcast SpoolManager's native table-and-sidebar reload after RME mapping
  changes so persisted multi-tool selections appear immediately in every open
  SpoolManager panel instead of waiting for its eventual background refresh.
- Show the native provider spool name and material for resolved firmware
  aliases, and recover the provider-backed base family when affected 6.8.1-RME
  builds incorrectly echo a custom profile into both loaded-filament fields.
- Let every mapping row open SpoolManager or Spoolman's own native spool
  selector while retaining the all-tools staged mapping workflow.

## 0.1.0b75 — 2026-08-18

- Keep SpoolManager profiles marked as templates selectable in filament
  mapping. Mapping preserves the existing profile ID so later synchronization
  recognizes the assignment instead of creating a duplicate or prompting
  again.

## 0.1.0b74 — 2026-08-18

- Show the complete provider spool inventory by default in every mapping
  selector, order compatible materials first, and refresh the provider whenever
  the mapper opens so independently added spools are immediately available.
- Materialize SpoolManager's explicit all-pages database query while its
  provider connection is still open, and reject count mismatches instead of
  silently presenting a partial mapping inventory.

## 0.1.0b73 — 2026-08-18

- Close RME Settings before opening SpoolManager's mapping panel, and route
  provider-change prompts directly to the appropriate complete mapping UI.
- Add an all-tool RME mapping dialog for Spoolman and built-in inventory with
  material-family filtering, an explicit all-materials view, ordered tools,
  printer manufacturer details, batch apply, and prefilled spool creation.
- Retrieve SpoolManager and Spoolman concrete inventories for mapping, including
  empty/inactive records, without allowing unavailable spools to displace usable
  entries in the firmware's limited preset slots.

## 0.1.0b72 — 2026-08-18

- Move loaded-filament mapping into a dedicated panel on SpoolManager's native
  Spools tab instead of requiring operators to manage profiles in RME settings.
- Keep an independent staged spool choice for every printer tool and apply all
  changed assignments as one validated provider update and one firmware sync.
- Add a per-tool **Create new** action that opens SpoolManager's own spool
  editor with the printer-reported material family, vendor, color,
  temperatures, and configured starting weight prefilled.
- Expand mapping rows from the reported printer loadout while machine discovery
  is still settling, clear only the mapped tool's pending draft, and safely
  label unassigned tools.

## 0.1.0b71 — 2026-08-18

- Match current firmware loadouts by their separate profile alias instead of
  comparing the provider alias with the base material family. Printer-to-
  provider synchronization now imports every reported MMU tool rather than
  repeatedly treating known profiles as unknown.
- Coalesce filament synchronization requests that arrive while another sync
  owns the bridge, then replay the combined request instead of silently
  dropping it. Add tool-by-tool provider snapshots, match decisions, queued
  batches, and machine-import details to the OctoPrint log.
- Show the manual tool-assignment table for SpoolManager and Spoolman as well
  as the built-in provider, with one independent selector for every logical
  tool reported by the machine.
- Persist unknown firmware profiles in a per-tool queue. All affected tools
  remain visible, may be configured in any order, and creating or dismissing
  one draft no longer discards the others.

## 0.1.0b70 — 2026-08-18

- Preserve whether Buddy explicitly reported separate material-family and
  profile fields. Provider enrichment can no longer make a legacy
  `S"PET-00L"` assignment look like authoritative `S"PETG" P"PET-00L"`
  firmware state.
- Make `M976 A` use the authoritative base family on current profiles and the
  exact profile alias on legacy or not-yet-migrated profiles, preventing
  `invalid batch or loaded-material mismatch` print cancellations.
- Make provider-change acceptance durable before serial synchronization,
  force-republish accepted profiles with `base=PETG`-style associations, and
  defer the accepted batch safely when a print owns the connection.
- Accumulate simultaneous SpoolManager changes for every affected tool and
  apply the full changed loadout instead of replacing the prompt with only the
  last tool event.
- Stop forwarding the informational `M117 Motors enabled.` message to RME
  printer displays.

## 0.1.0b69 — 2026-08-17

- Reorganize firmware and USB-storage actions into responsive button groups.
- Gracefully disconnect for plugin-initiated firmware update restarts and
  retry expected reconnects for a bounded three-minute window.
- Reset and retry OctoPrint connections that stall during an expected update
  handshake while leaving ordinary printer disconnects untouched.

## 0.1.0b68 — 2026-08-17

- Follow the maintained 6.6.3/6.8.1 asynchronous firmware-validation
  contract through completion. Every structured `state=validating` progress
  record now refreshes the host deadline before the unsolicited terminal
  ready/error result arrives.
- Exercise that workflow over the fragmented serial-link simulator and pin
  both maintained firmware branches to the separated material/profile wire
  format and base-material M976 validation contract.
- Preserve Orca's authoritative material family with current
  `S"PETG" P"PET-00L"` loadouts while retaining the narrow profile-alias
  translation needed by legacy profile-only reports.

## 0.1.0b67 — 2026-08-17

- Treat filament material family and custom profile identity as separate wire
  fields. New firmware reports `S"PLA" P"PLA-00D"`; legacy reports remain
  accepted, while provider spool matching uses the profile and all material
  consumers receive only the authoritative polymer family.

## 0.1.0b66 — 2026-08-17

- Support non-blocking firmware-candidate validation. An intermediate
  `RME_FIRMWARE state=validating` record now keeps the request pending until
  the asynchronously emitted ready/error result, while retaining the extended
  status deadline as a secondary compatibility guard.

## 0.1.0b65 — 2026-08-17

- Stop interpolating OctoPrint's core `printTime` and `printTimeLeft`
  observables from the RME workflow renderer. Core job updates are now the
  sole timing authority, eliminating rapid switching between stale and actual
  elapsed time.
- Render active RME workflow progress inside the normal OctoPrint progress
  container instead of appending a second bar. The native overall-print bar
  is restored automatically when the workflow completes or expires; the
  Dashboard plugin's native gauge is likewise swapped rather than doubled.
- Suppress and promote all firmware action notifications on a discovered RME
  printer while legacy notifications are disabled, independent of the
  transient session lease. Homing, hotend heating, bed heating, heat soak, and
  future RME phase messages now update workflow progress without filling
  OctoPrint's notification history.
- Translate slicer `M976 A` material fields on the serial wire from base names
  such as `PETG` to the exact firmware-loaded profile alias such as `PET-00L`.
  The source G-code remains unchanged, while Orca's physical tool, logical MMU
  slot, and calibration temperature satisfy current firmware's exact-name
  safety validation.

## 0.1.0b64 — 2026-08-17

- Deduplicate unchanged logical-to-physical tool mappings before publishing
  them to Nozzle Filament Validator, preventing repeated mapping callbacks
  from restarting validation after the user has continued a print.
- Continue publishing genuinely changed mappings, and republish the current
  mapping when the validator plugin instance is reloaded.
- Repair the OctoPrint test stub's module metadata so the documented unittest
  command exercises the integration suite under Python 3.12.

## 0.1.0b63 — 2026-08-16

- Promote legacy-only RME action notifications such as `Heating hotend 15%`
  into transient structured workflow state before suppressing their duplicate
  OctoPrint notification-history entries.
- Overlay that phase and percentage on the Dashboard plugin's normal GCode
  progress gauge in both bar and circle layouts. The underlying print
  completion value is left intact and returns unobscured when the RME phase
  completes or its legacy status lease expires.
- Continue rendering the core State-panel workflow strip as a fallback when
  the third-party Dashboard plugin is not installed.

## 0.1.0b62 — 2026-08-16

- Suppress legacy `//action:notification` mirrors while a structured RME
  session is active with legacy notifications disabled. Workflow and progress
  updates—including heater percentages—remain on the dashboard workflow bar
  without filling OctoPrint's notification history.
- Preserve action-based pause, resume, cancel, transport responses, and the
  legacy notification fallback when no structured RME session is active.
- Ignore Buddy's shared-nozzle `Invalid extruder -1` no-tool sentinel after
  unload/cleanup so OctoPrint does not incorrectly blacklist T0. Real invalid
  `Tn` reports remain visible.
- Keep cancel on Buddy's firmware-supported priority `M604` receiver. This is
  the current RME firmware's immediate streamed-print abort primitive; the
  numbered terminal display is OctoPrint's wire framing, not queue latency.

## 0.1.0b61 — 2026-08-16

- Recognize a standalone `; skip-rme-toolmapping` or
  `; skip-rme-spoolmapping` marker after Continuous Print's lifecycle-only
  `M77` / `@pause` prelude. Markers after actual print, motion, extrusion, or
  unfamiliar G-code remain unable to bypass the tool-mapping hold.
- Add a regression for the exact `M77`, `@pause`, `; skip_validation`, and RME
  opt-out control-file layout.

## 0.1.0b60 — 2026-08-16

- Stop sending the invalid `M865 S"---" L<n>` command for provider tools with
  no selected spool. Buddy 6.6.3 and 6.8.1 deliberately reject the display-only
  `---` name, and expose no metadata-only material-clear operation, so the
  existing firmware material assignment is now preserved.
- Continue clearing independent manufacturer metadata with its supported
  `@RME MANUFACTURER ASSIGN ... name=none` workflow.
- Map SpoolManager and Spoolman material labels such as `PLA_plus`, `PETG`,
  `TPU`, and `Nylon` onto the firmware user profile's built-in `base` preset,
  preserving the material-family parameters used by current firmware.
- Add regressions for the invalid-clear sequence and provider base-preset
  synchronization.
- Bound firmware `logical_tools` by its authoritative `tool_capacity`. This
  prevents a five-slot shared-nozzle MMU from becoming six OctoPrint
  extruders (`0` through `5`) when firmware's enabled count includes the
  shared physical extrusion path, and prevents provider synchronization from
  addressing the nonexistent sixth slot.

## 0.1.0b59 — 2026-08-16

- Latch the synchronous `beforePrintStarted` tool-mapping decision through
  OctoPrint's later asynchronous `PrintStarted` event, so a selected job that
  changes or disappears during startup cannot undo `; skip-rme-toolmapping`,
  `; skip-rme-spoolmapping`, or the inert-control-job exemption.
- Keep `PrintStarted` as a compatibility backstop when an OctoPrint connector
  does not invoke the synchronous script hook.
- Add a regression that reproduces the selected-job race between both start
  callbacks.

## 0.1.0b58 — 2026-08-16

- Allow an executable G-code file to bypass the RME tool-mapping preflight with
  a leading standalone `; skip-rme-toolmapping` comment.
- Accept `; skip-rme-spoolmapping` as an equivalent alias, while deliberately
  ignoring markers placed after the first executable command.
- Add regressions for both spellings and for the leading-comment boundary.
- Quietly defer automatic FILE capability, directory-list, and native Files
  index refreshes while printing instead of surfacing an HTTP 409; explicit
  storage mutations and transfers remain strictly blocked.

## 0.1.0b57 — 2026-08-16

- Document and test direct RME firmware commands from OctoPrint's Terminal
  using the complete `@RME ...` namespace; replies remain visible in the
  normal Terminal stream.
- Latch operator Terminal/API RME commands out while an acknowledged upload
  owns the transport, without blocking the plugin-tagged frames belonging to
  that transfer.

## 0.1.0b56 — 2026-08-16

- Do not acquire the multi-tool mapping hold for provably inert, comment-only
  text G-code jobs such as Continuous Print's
  `ContinuousPrint/tmp/continuousprint_start_print.gcode` control file.
- Keep inaccessible, unfamiliar, executable, and binary jobs conservatively
  protected by the mapping preflight.
- Make legitimate mapping holds visible immediately through a persistent
  browser notification and actionable RME top-bar controls instead of leaving
  OctoPrint apparently stuck in `Starting`.
- Treat transitional OctoPrint states as exclusive serial-queue ownership and
  defer provider/filament configuration writes until the job is fully idle.
  This prevents Continuous Print's immediate pause from interleaving a full
  synchronization batch with numbered job lines and wedging firmware resends.
- Add regressions for both inert Continuous Print control jobs and executable
  multi-tool G-code, plus the `Pausing` synchronization latch.

## 0.1.0b55 — 2026-08-16

- Correct Core One+ MMU printer profiles when the connection-time machine
  query runs before the MMU finishes enabling. Current firmware can initially
  report one logical tool even though its capacity is five.
- Treat later `M865 Q` loadout records as authoritative enabled-tool evidence,
  expand the discovered count through `T4`, and automatically reapply a
  five-extruder OctoPrint profile with `sharedNozzle=true`.
- Add a regression test for the complete one-hotend, five-slot shared-nozzle
  profile transition. All 105 tests pass.

## 0.1.0b54 — 2026-08-16

- Allow up to 120 seconds for authoritative firmware-stage queries. Current
  Buddy RME 6.6.3 and 6.8.1 synchronously hash the complete protected BBF
  candidate before replying, so slower USB media can legitimately exceed the
  generic 20-second command deadline after an otherwise successful upload.
- Supply `size` as well as `date` on synthetic printer-storage folder rows so
  OctoPrint's built-in file-list bindings never evaluate an absent property.
- Extend the fragmented serial-link firmware peer with delayed candidate
  hashing and prove that a completed binary upload remains verifiable beyond
  the generic command timeout.
- Revalidate the 104-test suite against current maintained firmware tips
  `30fb59e81e` (6.6.3) and `25dcb1e09e` (6.8.1), including their shared
  512-byte, three-frame binary contract and durable partial-file workflow.

## 0.1.0b53 — 2026-08-16

- Validate the same FIFO-safe 512-byte, three-frame binary upload contract on
  both maintained Buddy RME firmware lines, 6.6.3 and 6.8.1.
- Replace stale literal transport assertions with checks against the firmware's
  authoritative shared constants, so future capability drift fails the
  cross-repository host suite.
- Revalidate all 103 plugin tests, including fragmented serial transfer,
  cumulative acknowledgements, recovery, abort, durable resume, fallback,
  atomic publication, and firmware selection.

## 0.1.0b52 — 2026-08-16

- Align the fragmented serial firmware peer with Buddy RME 6.8.1's safe
  512-byte, three-frame binary upload window. The complete negotiated wire
  backlog now fits the printer's 2048-byte CDC receive FIFO.
- Read binary transport constants from the firmware's authoritative shared
  transfer header rather than requiring duplicated literals in the service
  implementation.
- Revalidate binary upload, cumulative ACKs, NACK recovery, confirmed abort,
  inactivity suspension, durable resume, transport fallback, publication, and
  firmware flash selection against the updated firmware contract. The complete
  plugin suite passes 103/103 tests.

## 0.1.0b51 — 2026-08-16

- Validate the plugin against maintained Buddy RME 6.6.3 (`32214273b2`) and
  the 6.8.1 RME release (`afed6d77cb`), whose host protocol and integration
  documents are identical.
- Handle the shared `resume_failed offset=<committed> resumable=1` contract by
  retrying only the exact same BEGIN while retaining the durable manifest and
  firmware-authoritative verified prefix.
- Extend the independent fragmented-serial firmware model with transient
  durable reopen/rehash failures and prove that retries neither reset to zero
  nor switch away from the matching upload.

## 0.1.0b50 — 2026-08-14

- Recover partial-file discard when firmware still has the interrupted
  text/bulk receiver open. A matching recovery BEGIN may correctly return
  `upload_state`; the plugin now confirms a line-mode ABORT of that existing
  receiver before clearing the durable host manifest.
- Make the independent serial firmware model reject a second BEGIN while its
  line receiver is active, and cover both successful and uncertain teardown.

## 0.1.0b49 — 2026-08-14

- Align workflow routing with current Buddy firmware `67ce9dac40` and validate
  it independently against the `v6.5.7-RME` release, adding the
  distinct INDX `filament_movement/not_moving` and
  `extrusion_flow_limit/flow_limit` conditions and their shared M1601
  Continue/Unload/Abort action query.
- Retain the original extrusion-fault cause while generic filament load/unload
  recovery progress runs, then clear it when recovery closes or the print
  finishes, fails, or is canceled.
- Extend protocol, UI, firmware-source-contract, and lifecycle tests for the
  new M591/M1601 workflow contract and the shared 6.5.7/6.6.3 FILE transport.

## 0.1.0b48 — 2026-08-13

- Align with current Buddy firmware `de72137518448a4627d9de427e3a5711feb8a772`
  (6.6.3 RME build 13), including the shared 384-byte/four-command bulk
  contract, 2048-byte CDC receive FIFO, and unified 10-second upload timeout.
- Parse the new `RME_FILE_SUSPENDED` record for bulk and legacy transfers and
  resume the firmware-authoritative committed prefix with a matching BEGIN.
  Suspension notifications racing a cumulative ACK are retained between
  exchanges, including the final ACK-to-END boundary.
- Remove the obsolete binary and text-bulk send delays now that firmware owns
  enough receive backlog for its advertised window. Treat an unlocated
  `upload_state` failure as an integrity error and require a confirmed ABORT
  instead of replaying an uncertain window.
- Extend the fragmented serial-link firmware model with bulk, legacy, and
  ACK-boundary suspension recovery. Source-contract checks now follow the
  firmware's shared transfer header and verify its FIFO capacity, generic
  timeout, suspension record, and activity tracking.

## 0.1.0b47 — 2026-08-13

- Allow printer-storage action buttons to wrap across rows inside the settings
  panel. Long action sets such as Download, Flash, Rename, Move, and Delete no
  longer overflow the table or get clipped at narrower panel widths.

## 0.1.0b46 — 2026-08-13

- Pace binary frames and bulk text chunks so the current Buddy firmware's
  Marlin/USB task gets a scheduler turn between writes. This works around the
  observed live-parser corruption that duplicated part of a Base64 payload,
  treated it as an unknown command, and stranded the upload in `upload_state`.
- Drain stale errors from an already-pipelined bulk window and retry the same
  verified offset twice. If firmware still cannot reconcile the window, issue
  `FILE ABORT` and require its acknowledgement before ordinary traffic resumes.
- Extend the hard transport lock to an unconfirmed line-upload teardown as well
  as raw binary teardown, with an accurate operator warning in either case.
- Exercise repeated binary inactivity, bulk parser rejection, inter-command
  pacing, safe confirmed discard, and both successful and terminal recovery in
  the fragmented serial-link firmware simulator.

## 0.1.0b45 — 2026-08-13

- Replace the upload happy-path simulator with an independent firmware state
  model driven through fragmented serial bytes. It validates CRCs, offsets,
  cumulative ACK cadence, durable resume state, transport ownership, final
  SHA-256, protected firmware publication, and flash selection.
- Exercise CRC corruption at every position in the current eight-frame binary
  window, inactivity suspension/resume, boundary sizes around binary chunks
  and ACK windows, multiple serial fragmentation patterns, and both ordinary
  file and firmware workflows.
- Add a full wire-level recovery test for raw writer failure followed by a
  corrupted bulk Base64 line and verified-prefix legacy completion. This test
  exposed and now fixes trailing pipelined `upload_state` errors overwriting
  the causal `decode_failed` response.
- Check the simulator's transport constants and preserved-NACK ACK state
  directly against the adjacent current Buddy firmware checkout when present.

## 0.1.0b44 — 2026-08-13

- Match current Buddy firmware's preserved binary ACK-window cadence after a
  NACK. The host now sends only the remaining frames in the open eight-frame
  window, preventing an early cumulative ACK from being ignored until the
  printer suspends the upload for inactivity.
- Resume an authoritative `inactivity_timeout` suspension in binary mode up to
  two times before changing transports, retaining the firmware-verified prefix
  and the fast raw path.
- If a bulk fallback itself reports `decode_failed` or `chunk_too_large`,
  resume the same verified partial with bounded legacy chunks and finalize it
  with the matching text command.
- Extend the fragmented serial-link simulator with firmware-accurate NACK
  cadence and inactivity suspension/resume scenarios.

## 0.1.0b43 — 2026-08-13

- Corrected saved-lighting synchronization to match the current Buddy
  firmware's `LightState` storage: `deep_idle` occupies the least-significant
  byte and `printing` the most-significant byte (`0xPPAAIIDD`). Both UI decode
  and `LIGHT SET` encoding now use the firmware implementation's byte order.
- Prefer the firmware's authoritative decoded `RME_LIGHT_STATE` records when
  populating the four saved-lighting columns, with packed decoding retained as
  a fallback for an incomplete snapshot.

## 0.1.0b42 — 2026-08-13

- Keep each raw binary window open until its cumulative ACK reaches that
  window's target offset (or a NACK arrives). A delayed ACK from the preceding
  window can no longer be misclassified as an incomplete current-window ACK,
  avoiding an unnecessary binary teardown and `upload_state` bulk fallback.
- Supply the core OctoPrint Files view's required `date` property on synthetic
  RME SD-card files and folders. Current firmware does not expose FILE LIST
  mtimes, so the value is explicitly unknown rather than fabricated.

## 0.1.0b41 — 2026-08-12

- Aligned with Buddy firmware `50293bda570fd5a0ca6771baca81a06fd7b4e5f5`
  and its hidden-artifact contract. Private `FWUPD.RME`, `FWUPD.UI`,
  `.rme-part`, `.rme-meta`, and `.rme-old` files are never inferred from an
  ordinary USB listing.
- Added a synchronous, atomic host transfer manifest written before every FILE
  BEGIN. The exact destination, byte count, SHA-256, retained Pi source, and
  selected transport now survive OctoPrint restarts and printer reconnects.
- Added explicit Resume and Discard workflows for interrupted uploads. Resume
  repeats the identical BEGIN and honors the firmware-recovered offset;
  discard uses text/bulk BEGIN followed by a confirmed line-mode ABORT so the
  firmware removes the partial and metadata together.
- Retain line-mode partials after transport failures and cancellation instead
  of issuing an unconfirmed implicit ABORT. Provenance is cleared only after a
  verified completion record or `RME_FILE_ABORTED`.
- Added lost-manifest cleanup for a user-supplied final path. It probes and
  deletes only the mechanically derived `.rme-part` and `.rme-meta` siblings,
  treats `not_found` as clean, and never scans, parses metadata, or touches
  `.rme-old`.
- Retain a durable copy of every upload source until completion/discard and
  expose interrupted-transfer status plus recovery actions in Settings and
  the top-bar transfer indicator.

## 0.1.0b40 — 2026-08-12

- Aligned upload transport selection with current Buddy firmware
  `e20edcbb946f0c8b6eb61b0e517e91af3a3dabc0`: `binary=1` now directly selects
  the documented raw path without the removed `binary_resync` compatibility
  gate.
- Use the firmware-negotiated 1024-byte/eight-frame binary window and
  384-byte/four-command bulk window without the obsolete host-side frame
  reductions or pacing added for the now-fixed re-entrant parser corruption.
- Treat the current firmware's inactivity `RME_FILE_BINARY_SUSPENDED` record as
  authoritative line-mode recovery, retaining its durable prefix and avoiding
  a false reboot-required communication lock.
- Removed legacy M998 upload, M997 flash, protected-file STAT, and generic
  DELETE staging fallbacks. Firmware candidate status, unstage, and flash now
  use only the current FILE/FIRMWARE protocol and validate candidate size and
  SHA-256 before enabling installation.

## 0.1.0b39 — 2026-08-12

- Added the current firmware's authoritative `@RME FIRMWARE QUERY` lifecycle.
  The plugin now reports a candidate only when firmware returns `candidate=1`,
  preserves its verified size/SHA-256, distinguishes an unarmed ready candidate
  from `armed=1 state=restarting`, and clears stale UI state when firmware
  reports no candidate.
- Replaced generic deletion of protected `FWUPD.RME` with the idempotent
  `@RME FIRMWARE UNSTAGE` operation when `firmware_unstage=1` is advertised.
  Older firmware retains the provenance-gated compatibility fallback.
- Enabled the raw binary fast path for current firmware advertising a positive
  `binary_timeout_ms`, the documented bounded-recovery release contract, while
  keeping older firmware without either recovery capability on safe bulk.
- Added `RME_FILE_BINARY_SUSPENDED` handling so an inactivity recovery returns
  cleanly to line mode and resumes the durable prefix through bulk transport
  instead of falsely latching a reboot-required communication failure.
- Firmware uploads now require the authoritative ready candidate to match the
  uploaded byte count and SHA-256 before the UI enables flashing.

## 0.1.0b38 — 2026-08-12

- Disabled raw binary uploads for firmware that does not explicitly advertise
  `binary_resync=1`. Current firmware through `0702267843` can still become
  permanently silent at 512-byte payloads and ignore its abort frame, so its
  `binary=1` capability alone is not safe enough to enter raw mode.
- Use the paced, cumulative-ACK bulk transport for current firmware. This is
  slower than raw framing but retains byte-count/SHA-256 verification, atomic
  publication, durable resume, shared transfer latching, and—critically—keeps
  the printer in recoverable line mode.
- Extended the upstream firmware handoff with the capability gate required to
  re-enable binary transfers after bounded parser resynchronization is added.

## 0.1.0b37 — 2026-08-12

- Started current-firmware raw uploads at a reliable 512-byte CDC boundary and
  immediately reduce/cap the payload after reasoned CRC or oversize NACKs.
  Stale offset-mismatch responses from an already-sent window no longer hide
  the diagnostic that should drive recovery.
- Added Upload candidate and Upload and flash actions to `.BBF` entries in
  OctoPrint's standard local Files sidebar. These use the same print/transfer
  exclusion, verification, progress, recovery, and explicit flash workflow as
  firmware selected in RME settings.
- Parsed the current firmware's schema-2 lighting state matrix, live state, and
  timeout policy while preserving event-driven refresh behavior and avoiding
  periodic configuration polling.
- Added `FIRMWARE_UPSTREAM_REQUIRED_FIXES.md`, validated against firmware
  `0702267843`, covering raw-parser resynchronization, abort/reconnect recovery,
  authoritative candidate/bootloader-stage reporting, unstage, shared latches,
  and free-air INDEX PA calibration followed by pellet-forming wiping.

## 0.1.0b36 — 2026-08-12

- Added an idempotent “Unstage from printer” action that removes only the
  protected `FWUPD.RME` candidate and preserves firmware files stored on the
  Pi and ordinary BBFs downloaded by Prusa Connect.
- Stopped persisting connection-local workflow/prompt records and reconcile a
  restored protected candidate only when the plugin already has upload
  provenance; arbitrary USB firmware files are never promoted into update state.
- Renamed the pre-flash state from “staged” to “ready”: a verified
  `FWUPD.RME` candidate is not described as bootloader-staged until firmware
  actually confirms the M997 restart handoff.
- Distinguished a queued FILE FLASH acknowledgement from the firmware's actual
  `RME_FIRMWARE_RESTART` confirmation. A later authoritative
  `RME_SESSION ... printer_state=IDLE` clears a stale handoff instead of
  canceling a valid print.
- Released the direct transfer-conflict job hold during cancellation, allowing
  OctoPrint to leave `Cancelling` after an interlocked print start.
- Allowed long firmware workflow messages to wrap in the top workflow strip so
  their status, progress, and elapsed time remain readable on narrow screens.
- Documented the upstream `RME_FIRMWARE` status/unstage protocol needed for the
  firmware to distinguish a verified candidate from an armed bootloader update.

## 0.1.0b35 — 2026-08-12

- Matched the current firmware's durable, cross-transport upload-resume
  contract. A confirmed binary suspension now falls directly into a matching
  bulk or legacy BEGIN without sending the line-mode ABORT that would discard
  the verified partial file.
- Parsed the extended `RME_FILE_BINARY_ABORTED offset=... resumable=1` and
  structured FILE error records, preventing valid current-firmware responses
  from being mistaken for teardown timeouts that require a power cycle.
- Resumed legacy text fallback from the firmware-reported READY offset, so all
  three upload transports preserve an already committed prefix.
- Restored the firmware-advertised 1024-byte raw-frame fast path at startup,
  while retaining adaptive reduction after repeated NACKs.
- Confirmed that protected `FWUPD.RME` staging, explicit FILE FLASH, the shared
  RME/Connect/Link transfer latch, and INDX free-air PA capture/pellet wiping
  match the current on-disk firmware implementation and protocol docs.

## 0.1.0b34 — 2026-08-11

- Added host-side support for the firmware's shared RME/Prusa Connect/PrusaLink
  activity latch. `transfer_busy` and remote `printer_busy` responses now pause
  and retry the queued RME operation instead of turning ordinary contention
  into an upload failure.
- Kept OctoPrint's local RME operation lock held while waiting so file,
  firmware, and print actions cannot overtake one another.
- Delayed reservation of OctoPrint's raw writer until firmware has granted the
  binary upload and returned `RME_FILE_BINARY_READY`; a long Connect transfer
  can no longer wedge normal line traffic while an RME upload waits.
- Added `FIRMWARE_UPSTREAM_TRANSFER_LATCH.md`, a clean upstream-firmware
  handoff for the shared storage/print latch and INDX PA free-air pellet cycle.

## 0.1.0b33 — 2026-08-11

- Turned an unconfirmed binary teardown into a durable printer-reboot safety
  latch. The navbar and firmware settings show a persistent reboot warning,
  and the state survives OctoPrint restarts.
- Blocked RME commands, batches, keepalives, priority controls, file/firmware
  actions, session restoration, configuration discovery, and print starts
  while recovery is required. A connection attempted while latched is closed
  immediately so OctoPrint cannot continue normal serial traffic.
- Clear the latch automatically only when a firmware `start` banner proves a
  reboot. If that banner occurred while disconnected, settings provide an
  explicit “I rebooted the printer” confirmation before reconnecting.

## 0.1.0b32 — 2026-08-11

- Kept the navbar transfer percentage in a dedicated non-shrinking badge, so
  narrow headers may shorten the operation label without hiding progress.
- Started current-firmware binary uploads with reliable 512-byte atomic writes
  and halved frame pacing to 5 ms. After 16 clean cumulative-ACK windows the
  uploader restores larger frames up to the firmware's negotiated maximum;
  repeated NACKs still reduce them for recovery.
- Verified the firmware's hidden `/usb/FWUPD.RME` stage with a fresh `STAT`
  and exact byte count before enabling Flash. The UI now states explicitly
  that protected staged firmware is intentionally absent from the printer's
  ordinary BBF picker and must be installed with the plugin's FILE FLASH action.
- Disconnect OctoPrint after an unconfirmed raw abort so normal line traffic
  cannot continue feeding a firmware receiver that may still be in binary
  mode. The printer must then be reconnected or power-cycled before retrying.

## 0.1.0b31 — 2026-08-11

- Increased raw-frame pacing from 1 ms to 10 ms so Buddy's application-level
  binary decoder can drain CDC buffers without the NACK storms that reduced
  effective upload throughput. Negotiated 1024-byte frames still target about
  100 KiB/s, or roughly 40 seconds for a 4 MiB firmware image.
- Made `RME_FILE_BINARY_ABORTED` mandatory before returning to line mode. If
  raw abort cannot be confirmed, the upload stops with explicit recovery
  guidance and sends no ASCII abort or fallback command into an uncertain raw
  parser state. Disconnecting or power-cycling clears that safety latch.
- Made release of OctoPrint's reserved raw writer synchronous. After binary
  completion or abort, the plugin now waits for the sending hook to consume its
  sentinel and exit before queuing the acknowledged line-mode fence, removing
  the race that caused that fence itself to time out.

## 0.1.0b30 — 2026-08-11

- Added an acknowledged line-mode abort fence between a failed raw-binary
  upload and its text fallback. Bulk mode now starts only after the firmware
  confirms that binary parsing has ended and its upload state is empty,
  preventing immediate `upload_state` failures during fallback.
- Repeated binary NACKs at one offset now progressively reduce the raw frame
  size from the negotiated maximum before abandoning the fast transport. This
  improves recovery from marginal USB/CDC packet boundaries while retaining
  the firmware-advertised cumulative ACK window.

## 0.1.0b29 — 2026-08-11

- Stopped periodic session keepalive acknowledgements from being interpreted
  as newly opened sessions. The initial inactive-to-active lease transition
  still loads the complete configuration once, but subsequent ten-second
  keepalives no longer trigger repeated dialog, lock, theme, light, filament,
  color, manufacturer, and tool-map queries.

## 0.1.0b28 — 2026-08-11

- Prevented corrupted bulk-fallback bursts by limiting Base64 payloads to 192
  bytes and pacing the firmware's four-command cumulative-ACK window.
- A recoverable binary-transfer failure now applies only to that operation;
  later uploads retry the preferred fast binary transport instead of remaining
  downgraded to bulk mode until OctoPrint restarts.
- Made print jobs and printer file/firmware operations mutually exclusive:
  active prints reject storage and firmware actions, while a print that races
  an active transfer or flash is held and canceled without injecting a serial
  cancel command into the transfer stream.

## 0.1.0b27 — 2026-08-11

- Added live firmware and printer-file transfer status to the RME/MMU navbar
  item, including compact percentage text, operation-specific icons, detailed
  hover/dropdown text, and a dropdown progress bar.
- Navbar progress covers browser-to-OctoPrint firmware/file uploads,
  OctoPrint-to-printer firmware/file uploads, printer-to-Pi downloads,
  verification, flashing, and restart handoff states.
- Kept exclusive ownership of OctoPrint's serial writer for the complete raw
  upload, paced CDC frame boundaries, and extended stale-NACK draining so
  background queries cannot corrupt a binary firmware transfer.
- Matched RME firmware build 8's renamed session lease and protected
  `FWUPD.RME` staging/explicit-flash contract.

## 0.1.0b26 — 2026-08-10

- Fixed pipelined binary recovery counting NACKs from already-in-flight frames
  as separate failed retransmissions at the same offset.
- After a binary NACK, the uploader now drains the rejected window before
  retransmitting from the committed offset. It retains the negotiated
  eight-frame cadence because current firmware emits cumulative ACKs only at
  that boundary (or the end of the file).

## 0.1.0b25 — 2026-08-10

- Removed the remaining timed filament-provider reconciliation and its obsolete
  interval setting. SpoolManager, Spoolman, and the built-in provider now
  synchronize only on connection, provider events, explicit user actions, or
  relevant revisioned firmware changes.
- Idle connections no longer poll statistics, firmware configuration, or
  filament providers. The required `@RME SESSION KEEPALIVE` every 10 seconds is
  retained because current firmware expires the RME control lease after 30
  seconds without it.

## 0.1.0b24 — 2026-08-10

- Aligned the plugin with the current Buddy RME 6.6.3 protocol: binary upload
  frames now use the firmware-negotiated size (currently 1024 bytes), and
  session baud hints, memory statistics, binary-read control records, binary
  abort confirmation, and firmware-restart records are parsed and preserved.
- Raw uploads now keep exclusive ownership of OctoPrint's serial writer until
  the firmware confirms `RME_FILE_BINARY_COMPLETE` or
  `RME_FILE_BINARY_ABORTED`; normal line traffic can no longer resume during
  the firmware's final hash/rename or abort transition.
- Binary upload cancellation now performs one confirmed abort handshake.
- Fast raw downloads remain on the protocol's supported Base64 fallback because
  OctoPrint 1.11.2 owns and decodes its serial `readline()` before plugin hooks;
  attempting a second raw reader would corrupt the shared receive stream.

## 0.1.0b23 — 2026-08-10

- Firmware and USB uploads now prefer the negotiated raw-binary transport:
  CRC32 frames in eight-frame cumulative-ACK windows.
- Raw transfers exclusively reserve OctoPrint's existing serial writer thread,
  preventing normal G-code or plugin traffic from being interleaved while the
  firmware's receiver is in binary mode.
- Binary NACKs retry from the firmware's last committed offset; failed raw
  negotiation or transport safely aborts and falls back to text bulk upload.
- Upload completion still requires firmware-side byte-count and full-file
  SHA-256 verification before the atomic file is exposed or flashed.

## 0.1.0b22 — 2026-08-10

- Fixed firmware and USB uploads failing with `write_failed` when the
  negotiated 384-byte Base64 chunks produced commands longer than the safe
  OctoPrint serial-command boundary.
- Text-mode bulk uploads now use 320-byte chunks while retaining the firmware's
  four-command cumulative acknowledgement window.

## 0.1.0b21 — 2026-08-10

- Fixed a provider synchronization feedback loop that repeatedly rewrote RME
  colors, filament presets, and manufacturer assignments, then queried the
  complete firmware catalogs again.
- Provider-originated transaction acknowledgements now advance session state
  without scheduling another configuration refresh.
- Unchanged provider snapshots are now idempotent, while reconnects and actual
  provider metadata or selection changes still publish to the firmware.

## 0.1.0b20 — 2026-08-10

- Removed the obsolete configurable statistics polling interval and all
  steady-state `@RME STATS QUERY` traffic.
- Kept one statistics capability/snapshot query after RME discovery and one
  supported snapshot refresh after each print completes.

## 0.1.0b19 — 2026-08-10

- Replaced request-context-bound printer downloads with atomic background
  printer-to-Pi jobs, byte-count validation, live progress, durable Pi copies,
  and a stable follow-up browser download.
- Added explicit **Download to Pi** and **Download to device** choices; the
  latter completes the printer transfer on the Pi before sending the file to
  the browser.
- Integrated RME USB files into OctoPrint's native Files view in place of its
  line-based SD listing, including RME-backed upload, download, rename, move,
  and delete actions.
- Added `.gcode`, `.gco`, `.bgcode`, `.bbf`, and Buddy dump `.bin` visibility
  while preventing firmware/dump artifacts from being selected or sliced.
- Suppressed native `M20` refreshes only after positive RME FILE discovery and
  retained normal OctoPrint SD behavior for non-RME printers.

## 0.1.0b18 — 2026-08-10

- Deferred statistics polling and event-triggered configuration snapshots while
  printing or paused so background RME reads cannot compete with streamed job
  G-code in OctoPrint's normal command queue.
- Deferred automatic manufacturer/profile publication until the active job
  finishes, then reconciled it automatically.
- Kept the minimal RME session keepalive active during jobs so remote workflow
  and error events remain available without enabling telemetry polling.

## 0.1.0b17 — 2026-08-10

- Fixed current Buddy `loaded_filament` parsing so its manufacturer field no
  longer prevents color, material, or provider selection synchronization.
- Made SpoolManager and Spoolman authoritative whenever either configured
  provider is available; the local inventory is now only a no-provider
  fallback.
- Added bidirectional RME manufacturer profile and assignment bridging, plus
  external-provider custom color profile publication.
- Replaced local spool editing controls with a clear provider ownership message
  while an external inventory provider is active.
- Removed the redundant restart-required settings banner and obsolete direct
  user-filament editor.
- Avoided unchanged periodic profile rewrites to reduce serial and UI churn.

## 0.1.0b16 — 2026-08-09

- Negotiated the current RME FILE capabilities and accelerated uploads with
  four-frame, 384-byte bulk windows and cumulative acknowledgements, while
  retaining the legacy 48-byte fallback.
- Adopted `events=31`, revisioned `RME_CHANGE` synchronization, per-mutation
  transaction IDs, gap recovery, and event-driven domain refreshes instead of
  steady-state printer settings polling.
- Coalesced serial-record persistence and WebSocket publication, stopped
  rebuilding unchanged spool selectors, and animation-frame-throttled core UI
  rendering to remove plugin-caused UI churn.
- Added separate browser-to-Pi firmware upload progress using OctoPrint's
  authenticated form client.
- Simplified theme editing to one clickable color swatch per field and removed
  blind Encoder, Click, Back, and Home controls from Settings.

## 0.1.0b15 — 2026-08-09

- Reported firmware staging as queued while waiting for the serialized printer
  USB service and explicitly stated that no bytes have been sent yet.
- Changed the status to starting only after the RME FILE operation lock is
  acquired immediately before `WRITE_BEGIN`.
- Made cancellation of a queued firmware transfer leave the unrelated USB
  operation ahead of it untouched and stop before the first firmware command.

## 0.1.0b14 — 2026-08-09

- Recovered manufacturer, display name, provider, and spool identity for
  printer loadout records by matching firmware aliases against the active
  SpoolManager, Spoolman, or built-in provider table.
- Displayed known manufacturers in loadout, top-bar tool, and inventory labels;
  printer-only materials remain correctly marked as unknown.
- Added a confirmed **Delete from Pi** action beside the firmware picker and
  clarified that printer-side BBFs are deleted through the USB storage browser.

## 0.1.0b13 — 2026-08-09

- Fixed legacy M998 firmware staging on installed RME builds by adding the
  Marlin string-argument sentinel required for the handler to see `P0`–`P3`.
- Replaced OctoPrint SD-card uploads with serialized, acknowledged, SHA-256
  verified RME FILE transfers whenever the printer advertises FILE WRITE.
- Made firmware transfer errors process-local, cleared them at the next
  transfer or automatically after 30 seconds, and excluded them from restart
  persistence.
- Added compact, visually selectable RME theme presets and tightened theme
  swatch/editor spacing.
- Promoted pending filament-provider resynchronization to a persistent global
  OctoPrint notification in addition to the top-bar actions.
- Reported `MMU idle` when no tool is active and displayed firmware MMU phase
  messages such as FINDA/nozzle loading in the compact top-bar status.

## 0.1.0b12 — 2026-08-09

- Queued firmware staging behind an in-progress USB capability probe or
  directory refresh instead of rejecting the request with a transient HTTP 409.

## 0.1.0b11 — 2026-08-09

- Staged and SHA-256-verified firmware through the current RME FILE service,
  avoiding the firmware's legacy `M998` numeric-phase parsing failure while
  retaining `M998` as a fallback for older RME builds.
- Triggered current-firmware bootloader handoff with `RME FILE FLASH` after a
  verified stage, including the existing one-click stage-and-flash workflow.
- Added large live color swatches to the current and editable theme fields in
  Settings while retaining the exact hexadecimal values.
- Limited firmware cancellation to an active firmware transfer so it cannot
  interrupt an unrelated USB storage operation.

## 0.1.0b10 — 2026-08-09

- Added an RME `/usb` storage browser with directory navigation, authenticated
  binary downloads, SHA-256-verified atomic uploads, mkdir, rename, delete,
  print, and BBF flash controls.
- Parsed the current firmware's `RME_FILE_*` records without corrupting file
  names and paths containing spaces, and serialized all 48-byte transactions.
- Fixed firmware workflow completion and empty-prompt records crashing the
  receive hook when no remote prompt was active.
- Ignored SpoolManager selection events that merely repeat the already-selected
  spool, preventing read-side event emission from causing prompts or writes.

## 0.1.0b9 — 2026-08-09

- Formatted firmware distance statistics as centimeters, meters, or kilometers
  and durations as compact seconds, minutes, hours, or days.
- Added RME printer settings for current/editable theme colors, lock behavior,
  temporary and persistent state-based lighting, filament presets, and remote
  screen navigation to the OctoPrint Settings page.
- Added explicit current-theme swatches and hex values to both Settings and the
  main RME controls.
- Added directional Printer → provider and Provider → printer filament sync,
  connection-time printer import, periodic printer polling, and persistent
  confirmation prompts before external provider selections change firmware.
- Added a one-click Stage and flash action that triggers the bootloader only
  after the selected BBF has transferred and passed printer-side verification.
- Refocused the RME tab on live firmware activity, tool/filament state, machine
  information, and telemetry; routine controls, synchronization, inventory
  management, firmware updates, and configuration now live in Settings.

## 0.1.0b8 — 2026-08-09

- Added the required OctoPrint `atcommand.sending` hook for the reserved
  `@RME` namespace. OctoPrint normally consumes every at-command locally and
  skips its serial write, which prevented machine discovery and all subsequent
  RME session traffic from ever reaching the firmware.

## 0.1.0b7 — 2026-08-09

- Added support for OctoPrint's spooled-upload contract. Large multipart files
  arrive as trusted `file.path` and `file.name` fields rather than an entry in
  Flask's `request.files`; both forms are now validated and stored atomically.

## 0.1.0b6 — 2026-08-09

- Fixed the OctoPrint body-size hook to return a blueprint-relative route.
  OctoPrint now registers the intended 33 MiB allowance on
  `/plugin/rme_compatibility/firmware` instead of double-prefixing the path and
  rejecting normal BBF uploads with a blank HTTP 400 before the plugin runs.

## 0.1.0b5 — 2026-08-09

- Fixed the native OctoPrint multipart upload path so root installations no
  longer interpret `//plugin/...` as a request to a host named `plugin`.

## 0.1.0b4 — 2026-08-09

- Routed browser-to-Pi firmware uploads through OctoPrint's authenticated
  multipart client so API-key and CSRF headers are applied consistently.
- Made firmware upload validation errors machine-readable and included the HTTP
  status and server explanation in the persistent browser notification.

## 0.1.0b3 — 2026-08-09

- Fixed the package-level Python compatibility declaration so OctoPrint 1.11
  no longer rejects the plugin as Python 2-only before importing it.
- Made the RME navbar item an always-visible frontend health indicator, with
  explicit disconnected, unsupported, ready, active-tool, and MMU states.
- Added live plugin discovery status and the complete firmware upload, staging,
  progress, verification, flash, and cancellation workflow to Settings.

## 0.1.0b2 — 2026-08-09

- Added an always-available OctoPrint navbar dropdown for RME multi-tool and
  MMU machines. It shows the active tool/material/color, remapped physical tool,
  all tool assignments, live MMU workflow state/progress, and firmware-provided
  recovery actions.
- Declared an explicit OctoPrint server restart after install/update and added
  a settings notice explaining that serial hooks, APIs, assets, and background
  services initialize after that restart.

## 0.1.0b1 — 2026-08-09

- Made SpoolManager, Spoolman, and built-in inventory mutually exclusive.
  Inactive-provider events are ignored, external selections clear stale
  built-in tool assignments, and an unavailable explicitly selected external
  provider is no longer silently replaced by built-in storage.

## 0.1.0.dev2 — 2026-08-09

- Added a live active-extruder indicator to both the RME tab and OctoPrint's
  main printer-state area.
- Displayed the logical tool, remapped physical tool, loaded material, color
  name, and a filament color swatch using firmware `M865 Q` metadata.
- Added immediate updates for transmitted `Tn` commands and refreshed loadout
  metadata after firmware-side filament workflows.
- Added dedicated presentation for the firmware's filament load/unload,
  chamber-vent, and filtration workflows while retaining every detailed MMU
  state/code, including selector, cutter, purge/ramming, homing, and test phases.
- Changed development tag guidance to OctoPrint-safe dotted versions, avoiding
  its legacy hyphen sanitization during update comparisons.
- Added capability-gated periodic polling of the split `RME_STATS`,
  `RME_STATS_OPERATIONS`, and `RME_STATS_FAILURES` response, preserving the
  firmware's meter/second units and distinct lifetime/reset failure counters.
- Added selectable SpoolManager and Spoolman providers plus a persistent
  built-in inventory fallback, with per-tool assignment controls in OctoPrint.
- Added an authenticated `filament-report` JSON endpoint for OrcaSlicer and
  other clients to poll inventory, printer selections, mapping, and colors.
- Added OrcaSlicer's auto-detected `selected-spools` endpoint alias.
- Routed pause, resume, and cancel service commands through OctoPrint's forced
  send path so RME firmware can consume them during blocking G-code.
- Kept elapsed print time and time remaining moving in OctoPrint while an RME
  blocking workflow is active.

## 0.1.0.dev1 — 2026-08-09

First development release.

- Added the RME event session, persistent remote workflow prompts, and named
  printer-dialog responses.
- Added bed-probing, heating, MMU, tool-change, runout, stuck-filament,
  firmware-update, and waste-bin progress details to OctoPrint.
- Added a synchronous print-start tool-mapping gate with an interaction-aware
  timeout and remapped Nozzle Filament Validator checks.
- Added bidirectional SpoolManager inventory, selection, color, material, and
  new-spool synchronization.
- Added machine-profile discovery, remote printer controls, and RME settings.
- Added acknowledged BBF upload, printer-side verification, and explicit
  bootloader flashing.
- Added Stable (`main`) and Beta (`beta`) OctoPrint update channels.
# 0.1.0b131

- Keep multi-temperature Auto PA under one calibration workflow and show the
  current tool, temperature and temperature-point number from firmware output.
- Preserve slash-separated temperature manifests unchanged; inspection queries
  remain read-only and do not replace an active calibration workflow.

