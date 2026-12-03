"""Write every ```mermaid block in README.md and docs/*.md to its own .mmd file for rendering in CI."""

import pathlib
import re
import sys

BLOCK = re.compile(r"^```mermaid\n(.*?)^```", re.M | re.S)


def main(out_dir):
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for source in [pathlib.Path("README.md"), *sorted(pathlib.Path("docs").glob("**/*.md"))]:
        text = source.read_text(encoding="utf-8")
        for n, block in enumerate(BLOCK.findall(text), start=1):
            name = f"{source.as_posix().replace('/', '__')}__{n}.mmd"
            (out / name).write_text(block, encoding="utf-8")
            print(name)
            count += 1
    if count == 0:
        sys.exit("no mermaid blocks found; the README diagrams went missing")


if __name__ == "__main__":
    main(sys.argv[1])
