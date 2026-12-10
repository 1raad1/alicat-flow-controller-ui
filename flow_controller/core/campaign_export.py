"""The campaign folder: one folder per tested case, beside the campaign file.

A campaign ``burner`` lives in a folder of its own::

    burner/
      burner.fcbo.json
      processed.csv             one row per test: the Export CSV table
      initial tests/            test folders pasted from earlier campaigns
      burner test 001/
        raw.csv                 every analyser record of the measurement window
        processed.csv           the test's row of Export CSV
        flow_log.csv            every flow-controller pass of the window
        test.json               the full test record, for importing elsewhere

``raw.csv`` has the columns of the MEXA receiver log, and ``flow_log.csv``
those of the acquisition log, each with the test, its ID and a ``phase``
(the response delay, the averaging window, or an average typed in by hand).
Both are written once, when the window is saved. The two ``processed.csv``
and ``test.json`` are rewritten whenever a test changes. The campaign file
stays the authoritative record: it cannot hold the individual samples (a
window may last an hour and a campaign may hold 500 tests), so they live
only here.

A test folder carries its own campaign's identity and settings in
``test.json``. Copied into another campaign's ``initial tests`` folder it is
imported like a test of an earlier campaign file.
"""

from __future__ import annotations

import csv
from datetime import timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from mexa_bridge.records import CSV_FIELDS, csv_row

from .csv_logger import build_header, format_row, order_units

SUFFIX = ".fcbo.json"
INITIAL_TESTS = "initial tests"
RAW = "raw.csv"
PROCESSED = "processed.csv"
FLOW_LOG = "flow_log.csv"
RECORD = "test.json"
RECORD_FORMAT = "flow-controller-bayesian-test"
RECORD_VERSION = 1
MAX_RECORD_BYTES = 5_000_000
MAX_FOLDERS = 500

PHASE_DELAY = "response delay"
PHASE_WINDOW = "window"
PHASE_ENTERED = "entered average"

KEY_COLUMNS = ("test", "trial_id", "phase")
RAW_COLUMNS = (*KEY_COLUMNS, "source", *CSV_FIELDS, "no_sem_entered")
FLOW_KEY_COLUMNS = (*KEY_COLUMNS, "timestamp_utc", "timestamp")


def campaign_name(campaign_path):
    name = Path(campaign_path).name
    return name[:-len(SUFFIX)] if name.lower().endswith(SUFFIX) else Path(name).stem


def campaign_folder(campaign_path):
    """The folder named after the campaign; the file's own folder when it is that one."""
    path = Path(campaign_path)
    name = campaign_name(path)
    return path.parent if path.parent.name == name else path.parent / name


def new_campaign_path(chosen):
    """Where a new campaign file goes so the campaign is a folder of its own."""
    path = Path(chosen)
    if not path.name.lower().endswith(SUFFIX):
        path = path.with_name(path.name + SUFFIX)
    folder = campaign_folder(path)
    return folder / path.name


def case_folder(campaign_path, number):
    return campaign_folder(campaign_path) / f"{campaign_name(campaign_path)} test {int(number):03d}"


def initial_tests_folder(campaign_path):
    return campaign_folder(campaign_path) / INITIAL_TESTS


def write_csv(path, header, rows):
    """Write a complete CSV, or leave the previous file as it was.

    Excel holds an open CSV locked, so the swap can fail; the caller reports
    that and the next save tries again.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(header), restval="",
                                    extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_csv_rows(path, header, rows):
    """Write a complete CSV from sequence rows, or leave the previous file as it was."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(list(header))
            writer.writerows(rows)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or ()), list(reader)


class WindowRecorder:
    """Every flow pass and analyser record of one test, from its first sample.

    It starts with the response delay, when there is one, so the transient
    the delay waits out is kept too; ``phase`` tells the two apart.
    """

    def __init__(self, session):
        self.session = session
        selection = dict(session.selection)
        self.units = order_units(selection)
        self.flow_header = [*FLOW_KEY_COLUMNS[:4], *build_header(self.units, selection)]
        self.flow_rows = []
        self.raw_rows = []
        self._last_pass = None

    def add_pass(self, phase):
        """Record the session's latest pass, once."""
        stamp = getattr(self.session, "_latest_timestamp", None)
        if stamp is None:
            return
        if stamp == self._last_pass:
            # The pass that ends a response delay is the first one averaged.
            if phase == PHASE_WINDOW and self.flow_rows:
                self.flow_rows[-1][0] = PHASE_WINDOW
            return
        self._last_pass = stamp
        samples = self.session.latest_samples()
        cells = format_row(self.units, samples, self.session.phi_values(samples), stamp)
        self.flow_rows.append([phase, stamp.astimezone(timezone.utc).isoformat(), *cells])

    def add_analyser(self, sample, phase):
        row = csv_row(dict(sample.packet, received_at=sample.received_at))
        row.update(phase=phase, source="mexa_stream")
        self.raw_rows.append(row)

    def write(self, campaign_path, trial):
        """Write the test's ``raw.csv`` and ``flow_log.csv``; return its folder."""
        folder = case_folder(campaign_path, trial["number"])
        test_num = trial["number"]
        trial_id = trial["id"]
        key = {"test": test_num, "trial_id": trial_id}
        write_csv(folder / RAW, RAW_COLUMNS, (dict(row, **key) for row in self.raw_rows))
        write_csv_rows(folder / FLOW_LOG, self.flow_header,
                       ([test_num, trial_id, *row] for row in self.flow_rows))
        return folder


def copy_samples(source_folder, campaign_path, trial):
    """Bring an imported test's ``raw.csv`` and ``flow_log.csv`` into this campaign.

    The rows are renumbered as this campaign's test. The source keeps its own
    copies, so a file that is missing or unreadable only leaves the test
    without samples here.
    """
    if source_folder is None:
        return
    folder = case_folder(campaign_path, trial["number"])
    test_str = str(trial["number"])
    trial_id = str(trial["id"])
    for name in (RAW, FLOW_LOG):
        source = Path(source_folder) / name
        try:
            if not source.is_file():
                continue
            with source.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader, None) or []
                width = len(header)
                test_idx = header.index("test") if "test" in header else None
                id_idx = header.index("trial_id") if "trial_id" in header else None

                def _stream_rows():
                    for row in reader:
                        if len(row) < width:
                            row = row + [""] * (width - len(row))
                        elif len(row) > width:
                            row = row[:width]
                        if test_idx is not None:
                            row[test_idx] = test_str
                        if id_idx is not None:
                            row[id_idx] = trial_id
                        yield row

                write_csv_rows(folder / name, header, _stream_rows())
        except (OSError, csv.Error, UnicodeDecodeError):
            continue


def test_record(experiment, trial):
    """The self-contained record ``test.json`` holds."""
    return {"format": RECORD_FORMAT, "version": RECORD_VERSION,
            "campaign": {"id": experiment.data["id"], "file": experiment.path.name,
                         "config": experiment.data["config"]},
            "trial": trial}


def read_test_record(folder):
    """Read a test folder's ``test.json``; return it and its SHA-256."""
    path = Path(folder) / RECORD
    if path.stat().st_size > MAX_RECORD_BYTES:
        raise ValueError(f"{RECORD} exceeds {MAX_RECORD_BYTES // 1_000_000} MB.")
    raw = path.read_bytes()
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{RECORD} is not valid JSON.") from exc
    campaign = record.get("campaign") if isinstance(record, dict) else None
    if (not isinstance(record, dict) or record.get("format") != RECORD_FORMAT
            or record.get("version") != RECORD_VERSION or not isinstance(campaign, dict)
            or not isinstance(campaign.get("id"), str) or not campaign["id"]
            or not isinstance(campaign.get("file"), str) or not campaign["file"]
            or not isinstance(campaign.get("config"), dict)
            or not isinstance(record.get("trial"), dict)):
        raise ValueError(f"{RECORD} is not a Bayesian test record.")
    return record, hashlib.sha256(raw).hexdigest()


def initial_test_folders(campaign_path):
    """Every folder under ``initial tests`` that holds a ``test.json``, in name order.

    Whole campaign folders may be pasted in, so the search goes down to the
    test folders inside them.
    """
    root = initial_tests_folder(campaign_path)
    if not root.is_dir():
        return []
    folders = sorted({path.parent for path in root.rglob(RECORD) if path.is_file()},
                     key=lambda folder: str(folder).lower())
    if len(folders) > MAX_FOLDERS:
        raise ValueError(f"More than {MAX_FOLDERS} test folders in {root}.")
    return folders


def _trial_signature(trial):
    return hashlib.sha256(json.dumps(trial, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _refresh_raw(folder, trial):
    """Keep the typed-in average of a manual result as the last ``raw.csv`` row."""
    path = folder / RAW
    result = trial.get("result") or {}
    needs_manual_row = bool(result and result.get("source", "manual") == "manual")
    if path.is_file() and not needs_manual_row:
        text = path.read_text(encoding="utf-8-sig")
        first_line = text.splitlines()[0] if text else ""
        existing_header = next(csv.reader([first_line]), []) if first_line else []
        if all(col in existing_header for col in RAW_COLUMNS) and PHASE_ENTERED not in text:
            return
    header, rows = list(RAW_COLUMNS), []
    if path.is_file():
        header, rows = read_csv(path)
        header += [column for column in RAW_COLUMNS if column not in header]
    rows = [row for row in rows if row.get("phase") != PHASE_ENTERED]
    if needs_manual_row:
        rows.append({"test": trial["number"], "trial_id": trial["id"], "phase": PHASE_ENTERED,
                     "source": "manual", "no_ppm": result.get("no_ppm"),
                     "o2_percent": result.get("o2_percent"),
                     "no_sem_entered": result.get("no_sem")})
    write_csv(path, header, rows)


def _refresh_test(experiment, trial):
    folder = case_folder(experiment.path, trial["number"])
    folder.mkdir(parents=True, exist_ok=True)
    _refresh_raw(folder, trial)
    if not (folder / FLOW_LOG).is_file():
        # Measured before test folders existed: there are no passes to list.
        write_csv(folder / FLOW_LOG, FLOW_KEY_COLUMNS, [])
    _write_processed(experiment, folder / PROCESSED, [trial])
    write_text(folder / RECORD, json.dumps(test_record(experiment, trial), indent=2,
                                           allow_nan=False))


def _write_processed(experiment, path, trials):
    descriptor, temporary = tempfile.mkstemp(prefix=PROCESSED + ".", suffix=".tmp", dir=path.parent)
    os.close(descriptor)
    try:
        experiment.export_csv(temporary, trials=trials)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _reason(exc):
    return getattr(exc, "strerror", None) or str(exc) or type(exc).__name__


def refresh(experiment, cache):
    """Bring the campaign folder up to date; return a problem to report, or ``None``.

    ``cache`` maps each test ID to the state its folder was last written
    from, so an unchanged test is not written again; ``PROCESSED`` holds the
    state the campaign-wide table was last written from.
    """
    problems = []
    try:
        initial_tests_folder(experiment.path).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        problems.append(f"{INITIAL_TESTS}: {exc.strerror or exc}")
    # Compute per-trial signatures once and derive the campaign-wide signature from them.
    trial_sigs = [(_trial_signature(trial), trial) for trial in experiment.trials]
    table = campaign_folder(experiment.path) / PROCESSED
    signature = hashlib.sha256("|".join(sig for sig, _ in trial_sigs).encode()).hexdigest()
    if cache.get(PROCESSED) != signature or not table.is_file():
        try:
            _write_processed(experiment, table, experiment.trials)
            cache[PROCESSED] = signature
        except Exception as exc:  # noqa: BLE001 - the folder must never stop a save
            cache.pop(PROCESSED, None)
            problems.append(f"{PROCESSED}: {_reason(exc)}")
    for trial_sig, trial in trial_sigs:
        if not trial.get("window"):
            continue
        folder = case_folder(experiment.path, trial["number"])
        if cache.get(trial["id"]) == trial_sig and (folder / RECORD).is_file():
            continue
        try:
            _refresh_test(experiment, trial)
            cache[trial["id"]] = trial_sig
        except Exception as exc:  # noqa: BLE001 - the folder must never stop a save
            cache.pop(trial["id"], None)
            problems.append(f"{folder.name}: {_reason(exc)}")
    if not problems:
        return None
    return ("Could not update the campaign folder " + str(campaign_folder(experiment.path))
            + " (" + "; ".join(problems) + "). Close the file if it is open in another program; "
            "the next save tries again. The campaign file itself was saved.")
