"""Page readable results. Run model-supplied expressions only in the isolated child."""
import json
import re
import sys


def page(text, offset, char_offset, limit, cap, width, rx=None):
    room = cap - 120  # labels and cursor
    missing = "[No match]" if offset == char_offset == 1 else "[No more matches]"
    if "\n" not in text and len(text) > width:
        start = max(offset, char_offset) - 1
        size = min(limit or room, room)
        if rx:
            match = rx.search(text, start)
            if not match:
                return missing
            start = max(start, match.start() - size // 3)
        end = min(len(text), start + size)
        more = f"next offset {end + 1}" if end < len(text) else "end"
        return f"{start + 1}|{text[start:end]}\n[characters {start + 1}-{end} of {len(text)}; {more}]"

    lines = text.split("\n")
    width = min(width, room - 32) if limit or rx else room - 32
    rows = []
    hits = 0
    cursor = None
    # Search the complete text, including newlines, so anchors and multi-line
    # diagnostics work together. Report each matching line once per page.
    position = sum(len(line) + 1 for line in lines[:offset - 1])
    match = rx.search(text, position + char_offset - 1) if rx else None
    for n in range(offset, len(lines) + 1):
        line = lines[n-1]
        start = char_offset - 1 if n == offset else 0
        stop = position + len(line)
        if rx:
            if not match:
                break
            if match.start() > stop:
                position = stop + 1
                continue
            start = max(start, match.start() - position - width // 3)
            if match.end() <= stop + 1:
                match = rx.search(text, stop + 1)
        hits += 1
        if not cursor:
            prefix = f"{n}|"
            available = room - len(prefix) - 1
            part = line[start:start + width]
            if not rx and not limit and len(part) > available > 0 and len(line) > width:
                # A huge stdout line can follow a short receipt header.
                part = part[:available]
            if len(rows) >= (limit or 2000) or len(part) > available:
                cursor = f"next offset {n}"
            else:
                rows.append(prefix + part)
                room -= len(rows[-1]) + 1
                end = start + len(part)
                if end < len(line) and (not rx or rx.search(line, end)):
                    cursor = f"next offset {n}, char_offset {end + 1}"
            if cursor and not rx:
                break
        position = stop + 1
    body = "\n".join(rows)
    if rx:
        if not hits:
            return missing
        more = f"\n[{cursor}]" if cursor else ""
        return f"[{hits} matching lines of {len(lines)}]\n{body}{more}"
    return body + f"\n[lines {offset}-{offset + len(rows) - 1} of {len(lines)}; {cursor or 'end'}]"


if __name__ == "__main__":
    pattern, args = json.load(sys.stdin)
    try:
        answer = page(*args, rx=re.compile(pattern, re.MULTILINE))
    except (re.error, RecursionError, OverflowError) as exc:
        answer = f"Error: bad pattern: {exc}"
    sys.stdout.buffer.write(answer.encode("utf-8", "replace"))
