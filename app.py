import sys

from slidelogue.programs import (
    CHECK_FLAG,
    finish_with,
    give_back_library_path,
    use_own_programs,
    use_system_certificates,
)
from slidelogue.removal import DELETE_FLAG
from slidelogue.transcriber import TRANSCRIBE_FLAG

if __name__ == "__main__":
    give_back_library_path()
    use_system_certificates()
    use_own_programs()
    if sys.argv[1:2] == [TRANSCRIBE_FLAG]:
        from slidelogue.transcriber import main as transcribe

        finish_with(lambda: transcribe(sys.argv[2:]))
    if sys.argv[1:2] == [CHECK_FLAG]:
        from slidelogue.programs import check

        finish_with(check)
    if sys.argv[1:2] == [DELETE_FLAG]:
        from slidelogue.removal import main as delete

        finish_with(lambda: delete(sys.argv[2:]))

    from slidelogue.ui import main

    main()
