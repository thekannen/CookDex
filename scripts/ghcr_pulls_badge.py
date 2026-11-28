"""Write a shields.io endpoint badge with a GHCR package's total downloads.

GitHub has no API for container download counts, so this reads the number
from the package page. If the page can't be read or the number isn't found,
it exits non-zero and writes nothing, so the badge keeps its last value.
"""
import json
import re
import sys
import urllib.request

PAGE = "https://github.com/thekannen/CookDex/pkgs/container/cookdex"


def total_downloads(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    match = re.search(r"Total downloads\s+([\d.,]+\s*[KMB]?)", text, re.I)
    if not match:
        raise ValueError("no 'Total downloads' figure on the package page")
    return match.group(1).replace(" ", "").lower()


def main(out_path: str) -> None:
    request = urllib.request.Request(PAGE, headers={"User-Agent": "cookdex-pulls-badge"})
    with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
        html = response.read().decode("utf-8", "replace")
    badge = {"schemaVersion": 1, "label": "pulls", "message": total_downloads(html), "color": "2496ed", "namedLogo": "docker", "logoColor": "white"}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(badge, fh)
        fh.write("\n")
    print(json.dumps(badge))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "ghcr-pulls.json")
