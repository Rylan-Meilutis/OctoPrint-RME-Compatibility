# Per-print tools and fallback spools

## Before the file starts (9.2.0-RME and newer)

RME holds local text prints while the printer checks the slicer's compatibility
declarations. The LCD and OctoPrint show the same decision. Continue past an
informational firmware notice, review any warnings, or cancel. A fatal
incompatibility requires cancellation. Fix the slice or printer setup before
starting again. Disabling tool mapping does not turn off these checks.

On printers with a purge bucket, RME also sends the slicer's tool-change
count, or indexes tool selections when there is no total. If the printer
predicts an overflow, choose **Empty** and wait for the printer's prompt
before confirming **Done** after emptying it. **Print** continues with
monitoring; **Ignore** turns off monitoring for this job only. During a
print, use the active printer dialog to respond to a full bucket.

You only need to answer once. RME waits for printer confirmation; a mapping
timeout cannot approve a compatibility warning. If you change tools in
OctoPrint, check for an additional prompt about the mapped hardware.
Older firmware without the preview capability keeps the previous mapping
flow. Continuous Print control-only files do not start a new check.

## Tool selection

Starting a multi-tool job holds file transmission while RME reviews its tools.
The primary-tool suggestions match material first and minimize RGB color
distance without assigning one physical tool twice. Fallback buttons offer
only compatible loaded materials, sorted by closest color, excluding the
job's primary tools and already-selected backups. Select several in order;
click a selected backup to remove it. Different colors remain an explicit
user choice; suggestions do not automatically assign backups.

Apply tools and fallbacks queues the tool map, resets previous SpoolJoin chains,
adds this job's ordered chains, then releases the print. An empty selection
means no fallback for this print. Supported printers always require fallback
review, even when automatic primary mapping prompts are disabled. Configure
all backups before the preparation G-code; adding them later cannot redo
calibration that has already finished.

For local jobs whose OctoPrint upload date is less than 24 hours old, valid
current tool assignments with matching material and known requested color
can skip directly to fallback review. Missing metadata, old/future dates,
missing material, duplicate tools or color mismatches keep primary review
visible. Review or change primary tools opens it again. This is based on the
upload date, not the time a file was selected. The fallback review is never
bypassed or auto-confirmed by its timer.

Companion 6.9.0/6.10.1 firmware expands M976 batch and explicit G427 tool lists
using the live SpoolJoin chains. Auto PA Auto mode reuses each tool's valid
cache; On forces calibration and Off skips it. Select the mode under
Settings → RME Compatibility → Auto PA mode, or RME print controls in the
OctoPrint Control tab. The selection immediately saves on the printer.

Opening Settings no longer triggers a full RME configuration refresh or a
USB scan. Existing live state is shown immediately; periodic tune polling
and explicit refresh controls remain available. This removes an identified
source of extra work, not proof that every source of browser delay is fixed.

## Approval handoff and optional analysis

After a revision-matched firmware review commit (or validated legacy web
approval), the plugin queues `M75` before releasing the host's mapping hold.
This establishes serial-print mode before subsequent startup work. It does
not pick a tool, heat or move, and is never sent for an unapproved/stale review
or an opted-out Continuous Print helper. Firmware screen-transition timing
still requires hardware verification.

Mapping-default persistence runs separately after release; filesystem writes
must not hold up an approved job. Material/fallback validation remains required.
Optional mesh/end-move scans warm a bounded cache on file selection. Startup
does not wait for them: a miss keeps slicer probing and omits inferred automatic
completion capture for that job. Late results cannot alter a running print.

## Cancellation and post-print filtering

Post-print filtering is background work, not a reason to keep a job marked as
printing or cancelling. With an active RME session, a precise terminal firmware
snapshot (`STOPPED`, `FINISHED` or `IDLE`, with `pause_phase=none`) can recover
a missed OctoPrint cancellation-position callback. Only a host job already in
Cancelling is eligible. The normal core cancellation callback/queue marker
owns completion: no fake acknowledgements, forced Operational state, or
premature completion during motion, parking, pausing or other cleanup.
