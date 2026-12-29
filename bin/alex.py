# ALEX launcher (any OS): python bin/alex.py <command>. bin/alex (POSIX sh) and bin/alex.cmd (Windows) call this,
# so no shebang or executable bit is needed.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from troupe.cli import alex_main  # noqa: E402

sys.exit(alex_main())
