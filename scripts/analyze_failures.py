"""Create a case-by-case failure report from saved batch or single-case runs."""

import argparse
from datetime import datetime
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from pizzabench.batch import RESULTS_ROOT
from pizzabench.data_io import write_json
from pizzabench.failure_report import build_report, render_html


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path, help="Run folder, summary.json, or single-case result JSON")
    parser.add_argument("--output-dir", type=Path)
    options = parser.parse_args(argv)
    folder = options.output_dir or RESULTS_ROOT / datetime.now().strftime("failures_%Y%m%d_%H%M%S_%f")
    try:
        report = build_report(options.runs)
        folder.mkdir(parents=True, exist_ok=False)
        write_json(folder / "failure_analysis.json", report)
        (folder / "report.html").write_text(render_html(report, folder.resolve()), encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"REPORT {folder / 'report.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
