"""Report a finite set of privacy-scan categories, never log-provided values."""
import re
import sys
from pathlib import Path

MAX_LOG_BYTES = 1024 * 1024
# Finding labels emitted by privacy_check.inspect and its archive size guard.
# A new scanner label requires review here; unknown text stays withheld.
CATEGORIES = frozenset({
    'prohibited-file', 'private-key-material', 'mail-archiver-key-shaped',
    'provider-token-shaped', 'private-network-host', 'personal-local-path',
    'email-address-review', 'literal-credential-review', 'oversize-entry-unscanned',
})
FINDING = re.compile(r'Finding [0-9]+: ([a-z0-9, -]+); values and filenames withheld\.')


def categories(text):
    found = set()
    for line in text.splitlines():
        match = FINDING.fullmatch(line)
        if match:
            found.update(part.strip() for part in match[1].split(',')
                         if part.strip() in CATEGORIES)
    return sorted(found)


def main(args):
    if len(args) != 1:
        print('Finding categories: unavailable')
        return 2
    try:
        with Path(args[0]).open('rb') as handle:
            data = handle.read(MAX_LOG_BYTES + 1)
        if len(data) > MAX_LOG_BYTES:
            raise ValueError('scan bound')
    except (OSError, ValueError):
        print('Finding categories: unavailable')
        return 2
    result = categories(data.decode('utf-8', errors='replace'))
    print('Finding categories: ' + (' '.join(result) if result else 'none recognized'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
