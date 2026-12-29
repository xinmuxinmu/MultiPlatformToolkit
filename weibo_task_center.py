"""Run only Weibo's HTTP task center using the selected local account."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from modules.signin.task_center import main


if __name__ == "__main__":
    raise SystemExit(main())
