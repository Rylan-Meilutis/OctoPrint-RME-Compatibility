"""Bounded serial preview transport. Firmware, not the host, decides severity."""
import re
from urllib.parse import quote

# Mirror GCodeInfo::Load for text jobs. Only these declarations cross the
# service channel, never a full line of executable startup G-code.
_DECLARATION = re.compile(r"^(M862\.[1-6])\s*([A-Z].*)$", re.I)
_UPDATE = re.compile(r"^M115\s*U\s*(\d[0-9a-z.+_-]*)\s*$", re.I)
_TOTAL = re.compile(r"^;\s*total[ _]+tool[ _]*changes\s*[:=]\s*(\d+)\s*$", re.I)
_USAGE = re.compile(r"^;\s*filament(?:_| )used(?: \[(?:g|mm)\]|_mm|_g)\s*=\s*(.*)$", re.I)
_CHUNK = 1024 * 1024


def _header(path):
    # A thumbnail can exceed a megabyte. Follow the same 200-command
    # boundary as GCodeInfo without retaining a whole thumbnail in RAM.
    consumed = scanned = 0
    with open(path, "rb") as stream:
        while scanned < 200:
            raw = stream.readline(65536)
            if not raw:
                return
            if not consumed:
                raw = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
            consumed += len(raw)
            if consumed > 16 * _CHUNK:
                raise ValueError("G-code header too large to verify")
            if b"\0" in raw:
                raise ValueError("Binary G-code cannot be checked as a text job")
            if len(raw) == 65536 and not raw.endswith(b"\n"):
                raise ValueError("G-code header line too long to verify")
            code = raw.partition(b";")[0].decode("utf-8", "replace").strip()
            code = re.sub(r"^N\d+\s*", "", code, flags=re.I)
            code = re.sub(r"\s*\*\d+$", "", code)
            if not code or code.startswith("(") or re.match(r"^M486(?=\s|[A-Z]|$)", code, re.I):
                continue
            scanned += 1
            yield code


def read_preview(path, count, requirements=()):
    """Collect a bounded header and slicer summary, including large thumbnail files."""
    with open(path, "rb") as stream:
        head = stream.read(_CHUNK)
        stream.seek(0, 2)
        length = stream.tell()
        stream.seek(max(0, length - _CHUNK))
        tail = stream.read(_CHUNK) if length > _CHUNK else b""
    if b"\0" in head:
        raise ValueError("Binary G-code cannot be checked as a text job")
    changes = None
    used = selected = 0
    declarations = []
    for line in (head + b"\n" + tail).decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith(";"):
            total = _TOTAL.fullmatch(line)
            if total:
                changes = min(65535, int(total[1]))
            usage = _USAGE.fullmatch(line)
            if usage:
                for index, val in enumerate(re.split("[,;]", usage[1])[:count]):
                    try:
                        if float(val.strip()) > 0:
                            used |= 1 << index
                    except ValueError:
                        pass
    for code in _header(path):
        tool = re.match(r"^T([0-7])(?:\s|$)", code, re.I)
        if tool and int(tool[1]) < count:
            selected |= 1 << int(tool[1])
        check = _DECLARATION.fullmatch(code)
        update = _UPDATE.fullmatch(code)
        if check:
            value = check[1].upper() + " " + check[2].replace("\t", " ")
        elif update:
            value = "M115 U" + update[1]
        elif re.match(r"^(?:M115\s*U|M862\.[1-6])", code, re.I):
            raise ValueError("Invalid compatibility declaration in print file")
        else:
            continue
        if len(value) > 80 or "*" in value or not value.isascii() or not value.isprintable():
            raise ValueError("Unsupported compatibility declaration in print file")
        declarations.append(quote(value, safe=""))
    if not used and not selected:
        for row in requirements:
            used |= 1 << row["logical"]
    return dict(used=used or selected or 1, changes=changes, declarations=declarations)


def begin(preview, job_id, mapping):
    fields = "id=%d count=%d used=%d mapping=%d" % (
        job_id, len(preview["declarations"]), preview["used"], mapping)
    if preview["changes"] is not None:
        fields += " changes=%d" % preview["changes"]
    return "@RME PREFLIGHT BEGIN " + fields


def lines(preview, job_id, start):
    if not 0 <= start <= len(preview["declarations"]):
        raise ValueError("Invalid printer metadata offset")
    return ["@RME PREFLIGHT LINE id=%d n=%d data=%s" % (job_id, i, value)
            for i, value in enumerate(preview["declarations"]) if i >= start] + [
        "@RME PREFLIGHT SHOW id=%d" % job_id]


ACTIONS = {
    "loading": (),
    "update": ("continue",),
    "warning": ("abort", "print"),
    "fatal": ("abort",),
    "mapped_warning": ("abort", "print"),
    "mapped_fatal": ("abort",),
    "bucket": ("empty", "print", "ignore"),
    "parking": (),
    "empty": ("done",),
}


def prompt(record):
    stage = record["state"]
    if stage == "bucket":
        message = (
            "Purge bucket may overflow. Current: {fill} of {capacity}; "
            "estimated additional fill: {projected}; pause threshold: {threshold}. "
            "Print keeps monitoring on. Ignore turns it off for this print only."
        ).format(**record)
    elif stage in ("warning", "fatal", "mapped_warning", "mapped_fatal"):
        subject = "Selected tools" if stage.startswith("mapped_") else "G-code"
        message = ("%s incompatible. Printing is blocked: " % subject if stage.endswith("fatal")
                   else "Check %s compatibility: " % subject) + str(record.get("reason") or "See printer for details")
    elif stage == "update":
        message = "A newer firmware version is available: %s." % record.get("version", "see printer")
    elif stage == "parking":
        message = "Parking for purge bucket emptying. Wait for the printer to stop."
    elif stage == "empty":
        message = "Empty and reinstall the purge bucket, then confirm it is empty."
    else:
        message = "Checking firmware, printer compatibility and purge bucket…"
    return dict(kind="preflight", preflight_id=record["id"], stage=stage,
                actions=list(ACTIONS[stage]), message=message)
