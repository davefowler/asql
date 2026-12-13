"""Check the word lists of `asql/inflection.py` against a dictionary.

    uv run --all-extras --locked python scripts/inflection_words.py [WORDS] [--failures N]

`WORDS` is a file of one word per line (default `/usr/share/dict/words`,
Webster's Second on macOS and most Linux systems; it is not in the repo).

The lists in `asql/inflection.py` were made with this script: for each
ending that an English rule cannot decide without knowing the word, it
prints the dictionary's words with that ending (the candidates), and the
list kept in the module was cut from them by hand to the words in current
use, with newer words added. Run again it shows, for each list, how many
candidates the dictionary has, which entries of the list the dictionary
does not have (the additions), and the candidates left out.

It then runs both functions over every lower-case word of the dictionary,
taken as a singular:

- `singularize(w) == w`: a singular is left alone;
- `singularize(pluralize(w)) == w`: its plural is read back.

and prints the counts and a sample of the words that fail. Nothing asserts
on them: `tests/test_inflection.py` holds the words that must be right.
"""

from __future__ import annotations

import argparse
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from asql import inflection  # noqa: E402

LISTS: dict[str, tuple[str, frozenset[str]]] = {
    "-che": (r"che$", inflection._CHE_NOUNS),
    "-use after a consonant, e or i": (r"[^aou]use$", inflection._USE_NOUNS),
    "consonant + -u": (r"[^aeiou]u$", inflection._U_NOUNS),
    "-i": (r"i$", inflection._I_NOUNS),
    "consonant + -ie": (r"[^aeiou]ie$", inflection._IE_NOUNS),
    "-is": (r"is$", inflection._IS_NOUNS),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("words", nargs="?", default="/usr/share/dict/words")
    parser.add_argument("--failures", type=int, default=50)
    parser.add_argument("--candidates", action="store_true", help="print them all")
    args = parser.parse_args()

    words = sorted(
        {
            word
            for word in Path(args.words).read_text().split()
            if word.islower() and word.isalpha() and len(word) > 2
        }
    )
    known = set(words)
    print(f"{len(words)} lower-case words in {args.words}\n")

    for name, (pattern, kept) in LISTS.items():
        candidates = [word for word in words if re.search(pattern, word)]
        added = sorted(kept - known)
        left_out = [word for word in candidates if word not in kept]
        print(f"{name}: {len(candidates)} in the dictionary, {len(kept)} in the list")
        print(f"  not in the dictionary (added): {' '.join(added) or '-'}")
        if args.candidates:
            print(f"  left out: {' '.join(left_out)}")
    print()

    stays = [w for w in words if inflection.singularize(w) == w]
    back = [w for w in words if inflection.singularize(inflection.pluralize(w)) == w]
    print(f"singularize(w) == w:             {len(stays)} of {len(words)}")
    print(f"singularize(pluralize(w)) == w:  {len(back)} of {len(words)}")

    rng = random.Random(0)
    for title, passed, show in (
        ("cut as if a plural", stays, lambda w: inflection.singularize(w)),
        (
            "plural not read back",
            back,
            lambda w: (
                f"{inflection.pluralize(w)} -> "
                f"{inflection.singularize(inflection.pluralize(w))}"
            ),
        ),
    ):
        failed = sorted(set(words) - set(passed))
        sample = sorted(rng.sample(failed, min(args.failures, len(failed))))
        print(f"\n{title}: {len(failed)}; a sample of {len(sample)}:")
        for word in sample:
            print(f"  {word}: {show(word)}")


if __name__ == "__main__":
    main()
