"""Is a person approving this? Human-only huddle actions (rooms, tiers, gates,
approvals, releasing, deciding) ask through a native dialog that ntk's own
process shows, which needs a real click.

Why a dialog: an agent with a shell runs as the same user. It can read the
page's per-run token from the page itself, and it can fake a terminal with
`script` or `expect`. A dialog it didn't open and can't see is a higher bar.
It is not absolute: UI scripting by an app with macOS Accessibility permission
could click it. It also only guards the CLI and the page: a same-user process
that imports this package can call service.human_* directly. The digest's
list of changes is where you spot a change you didn't make.

macOS uses osascript; Linux uses zenity when it is installed. Elsewhere
`available()` is False: the CLI then falls back to its terminal prompt and the
page refuses human actions.
"""
import shutil
import subprocess
import sys

TIMEOUT = 120


def available():
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    return bool(shutil.which("zenity"))


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def confirm(what, detail=""):
    """Show the dialog. -> True only if the person clicked Approve."""
    text = "ntk huddle: %s" % what + ("\n\n" + detail if detail else "")
    try:
        if sys.platform == "darwin":
            script = ("display dialog %s with title \"ntk huddle\" buttons {\"Cancel\", \"Approve\"} "
                      "default button \"Cancel\" cancel button \"Cancel\" with icon caution "
                      "giving up after %d" % (_q(text[:900]), TIMEOUT))
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=TIMEOUT + 10)
            return r.returncode == 0 and "button returned:Approve" in r.stdout and "gave up:true" not in r.stdout
        r = subprocess.run(["zenity", "--question", "--title=ntk huddle", "--text=" + text[:900],
                            "--ok-label=Approve", "--cancel-label=Cancel", "--timeout=%d" % TIMEOUT],
                           capture_output=True, text=True, timeout=TIMEOUT + 10)
        return r.returncode == 0
    except Exception:
        return False
