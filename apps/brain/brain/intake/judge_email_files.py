"""Judge given refused email files again (#2047, owner ruling Q155).

Run inside the brain container:

    python -m brain.intake.judge_email_files ID [ID ...]            shows the answers only
    python -m brain.intake.judge_email_files ID [ID ...] --write    keeps every yes
    python -m brain.intake.judge_email_files ID [ID ...] --by-hand --write

``--by-hand`` is for a file a person looked at and the rule cannot recognize. The mark
stays on the file's link to its emails, and no later judging takes it away. An allowed
file is queued to be read, and must still pass the check for private papers there.
"""

from __future__ import annotations

import argparse

from brain.intake.email_files import judge_again


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--by-hand", action="store_true")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    for source_id in args.ids:
        answer = judge_again(source_id, by_hand=args.by_hand, write=args.write)
        print(f"{source_id} {answer}")


if __name__ == "__main__":
    main()
