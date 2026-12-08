"""Line protocol between the Python pipeline and the C GUI.

Every message is a single line on stdout:

    @@STATUS   <text>          stage change ("[mix] ...")
    @@DEBUG    <text>          one debug line
    @@WARN     <text>          non fatal problem
    @@ERROR    <text>          fatal problem
    @@PROGRESS <fraction> <label>
    @@DONE     <output path>

When the pipeline is run from a terminal the same lines are printed, so
the debug output is identical in both cases.
"""

import sys

PREFIX = "@@"


class Reporter:
    """Writes protocol lines to a stream (stdout by default)."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout

    def _line(self, tag, text):
        text = " ".join(str(text).split())  # one line, always
        self.stream.write("%s%s %s\n" % (PREFIX, tag, text))
        self.stream.flush()

    def status(self, text):
        self._line("STATUS", text)

    def debug(self, text):
        self._line("DEBUG", text)

    def warn(self, text):
        self._line("WARN", text)

    def error(self, text):
        self._line("ERROR", text)

    def progress(self, fraction, label=""):
        fraction = max(0.0, min(1.0, float(fraction)))
        self._line("PROGRESS", "%.4f %s" % (fraction, label))

    def done(self, path):
        self._line("DONE", path)


def parse_line(line):
    """Split a protocol line into (tag, payload); returns None if not ours."""
    if not line.startswith(PREFIX):
        return None
    body = line[len(PREFIX):]
    tag, _, payload = body.partition(" ")
    return tag.strip(), payload.strip()
