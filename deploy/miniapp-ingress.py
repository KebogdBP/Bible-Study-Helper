"""Publish the HTTPS address assigned to the Oracle Mini App ingress."""

from pathlib import Path
import re
import subprocess

ROOT = Path("/opt/bible-study-helper")
ADDRESS = Path("/run/bible-study-ingress/url")
URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")


def main():
    with subprocess.Popen(
        [str(ROOT / "bin/cloudflared"), "tunnel", "--no-autoupdate", "--protocol", "http2",
         "--url", "http://127.0.0.1:8786"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    ) as child:
        for line in child.stdout:
            found = URL.search(line)
            if found:
                temporary = ADDRESS.with_suffix(".new")
                temporary.write_text(found[0] + "\n")
                temporary.replace(ADDRESS)
            print(line.rstrip(),flush=True)
        return child.wait() or 1


if __name__ == "__main__":
    raise SystemExit(main())
