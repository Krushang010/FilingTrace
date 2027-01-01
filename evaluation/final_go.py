"""Starts the final test and waits when Windows holds a result file for a moment. The frozen test itself is not changed.

    python evaluation/final_go.py run        the same as final_test.py run. It goes on with the next question that is not saved
    python evaluation/final_go.py judge      also: sheet, report

Why: on 1 January 2027 the run stopped after F002, before F003 was asked, because Windows refused to replace final_run.json. Another program, such as a
virus scan, had it open. Saving the file again a moment later works.
What it does: only for files in evaluation/results and final_result.json, it tries to save again for up to two minutes. Questions, key, app, prompts,
money rules and scoring stay as they were frozen, and final_test.py still checks that before it starts.
"""
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
first = os.replace
WAIT = 120


def patient(source, target, **more):
    """os.replace, but a file of the test that is held by another program is tried again."""
    ours = Path(target).resolve().parent in (HERE / "results", HERE)
    end, pause, told = time.monotonic() + WAIT, .05, False
    while True:
        try:
            return first(source, target, **more)
        except PermissionError:
            if not ours or time.monotonic() > end:
                raise
            if pause > 1 and not told:
                print(f"  {Path(target).name} is held by another program. Waiting ...", flush=True)
                told = True
            time.sleep(pause)
            pause = min(pause * 2, 3)


if __name__ == "__main__":
    os.replace = patient
    import final_test
    final_test.main()
