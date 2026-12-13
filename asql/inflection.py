"""Singular and plural of table and key names.

    singularize("order_items")  -> "order_item"
    pluralize("category")       -> "categories"
    plural_forms("index")       -> ("indices", "indexes")
    singular_forms("bases")     -> ("base", "basis")

ASQL matches a table to its key by these: a join to `users` guesses the key
`user_id`, and a column `category_id` looks for a table `categories`. So the
words that matter are the ones tables are named with, and the two failures
that matter are a name that is already singular being cut again (`status` to
`statu`) and a plural going to a word nobody writes (`caches` to `cach`).

Three layers, the first that answers wins:

1. `_FORMS`: words given outright, each with a comment saying why.
2. Rules of this module for the endings an English rule cannot decide
   without knowing the word (`-ches`, `-uses`, `-ies`, `-is`, `-us`, `-men`,
   `-ics`), each with the list of words that take the less common reading.
   The lists were drawn from a dictionary and cut by hand to the words in
   use; `scripts/inflection_words.py` shows each list against the
   dictionary and measures both functions over all of it.
3. `pluralizer`, a port of the rules of JavaScript's `pluralize`.

The last word of a snake_case name is the one inflected (`sales_people`,
`event_data`), and case is kept.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import lru_cache

from pluralizer import Pluralizer

# The package is typed, but its `__init__` has no return annotation.
_RULES = Pluralizer()  # type: ignore[no-untyped-call]


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# --------------------------------------------------------------------------
# 1. Words given outright: (singular, plural, other accepted plurals...).
#
# The first row a form appears in decides what `singularize` and `pluralize`
# make of it; every row counts for `singular_forms` and `plural_forms`. A
# word with one form for both is written twice.
# --------------------------------------------------------------------------
_FORMS: tuple[tuple[str, ...], ...] = (
    # English has `datum`, but a table named `data` is keyed `data_id`: the
    # name is its own singular. `datum` (below) is its other singular.
    ("data", "data"),
    ("metadata", "metadata"),
    ("datum", "data"),
    # The same for `media`, keyed `media_id`; a `medium_id` column still
    # finds the table.
    ("media", "media"),
    ("medium", "media", "mediums"),
    # `bases` is the plural of both; a table of that name far more often
    # holds bases than the bases of something, so `base` comes first.
    ("base", "bases"),
    ("basis", "bases"),
    # The axes of a chart before the tool.
    ("axis", "axes"),
    ("axe", "axes"),
    ("ellipsis", "ellipses"),
    ("ellipse", "ellipses"),
    # A final s that is part of the word: the rules give `bia`, `len`,
    # `chao`, `pancrea`.
    ("bias", "biases"),
    ("lens", "lenses"),
    ("chaos", "chaos"),
    ("pancreas", "pancreases"),
    # One form, and not known to the rules as such: they add an s to the
    # first, and cut the s of the others (`clothe`, `rabie`).
    ("feedback", "feedback"),
    ("clothes", "clothes"),
    ("trousers", "trousers"),
    ("pants", "pants"),
    ("shears", "shears"),
    ("rabies", "rabies"),
    ("mumps", "mumps"),
    ("means", "means"),
    ("barracks", "barracks"),
    ("crossroads", "crossroads"),
    ("whereabouts", "whereabouts"),
    ("thanks", "thanks"),
    # -ey takes an s; the rules give `monies` and `smilies`, which are
    # accepted too.
    ("money", "moneys", "monies"),
    ("smiley", "smileys", "smilies"),
    # -sses is read as the plural of -ss (`classes`): `poss`.
    ("posse", "posses"),
    # A word in -man that is not a man: the rules give `germen`.
    ("german", "germans"),
    ("roman", "romans"),
    ("norman", "normans"),
    ("shaman", "shamans"),
    ("talisman", "talismans"),
    ("ottoman", "ottomans"),
    ("caiman", "caimans"),
    # Two accepted plurals, the usual one first. Where the rules give the
    # learned one alone (`schemata`, `foci`, `viri`, `syllabi`), the usual
    # one is put first here.
    ("index", "indices", "indexes"),
    ("matrix", "matrices", "matrixes"),
    ("vertex", "vertices", "vertexes"),
    ("appendix", "appendices", "appendixes"),
    ("schema", "schemas", "schemata"),
    ("formula", "formulas", "formulae"),
    ("antenna", "antennas", "antennae"),
    ("criterion", "criteria", "criterions"),
    ("person", "people", "persons"),
    ("cactus", "cacti", "cactuses"),
    ("focus", "focuses", "foci"),
    ("radius", "radii", "radiuses"),
    ("virus", "viruses"),
    ("syllabus", "syllabuses", "syllabi"),
    ("fungus", "fungi", "funguses"),
    ("nucleus", "nuclei", "nucleuses"),
    ("terminus", "termini", "terminuses"),
    ("octopus", "octopuses", "octopi"),
    ("corpus", "corpora", "corpuses"),
    ("genus", "genera", "genuses"),
    ("curriculum", "curricula", "curriculums"),
    ("memorandum", "memoranda", "memorandums"),
    ("millennium", "millennia", "millenniums"),
    ("stadium", "stadiums", "stadia"),
    ("forum", "forums", "fora"),
    ("bureau", "bureaus", "bureaux"),
    ("cargo", "cargoes", "cargos"),
    ("zero", "zeros", "zeroes"),
    ("staff", "staff", "staffs"),
)

# --------------------------------------------------------------------------
# 2. Endings that depend on the word. For each, the reading most words take
#    is the rule, and the words that take the other are listed.
# --------------------------------------------------------------------------

# -ches is the plural of -ch (`matches`, `branches`) unless the word is one
# of these in -che. From the dictionary's 108 words in -che, the nouns in
# use; `microfiche`, `moustache`, `quiche`, `tranche`, `gouache` and
# `stomachache` are not in it and were added.
_CHE_NOUNS = _words(
    """ache backache bellyache earache headache heartache stomachache toothache
    apache avalanche barouche brioche cache capuche cartouche cliche
    cloche creche douche fiche gouache guilloche microfiche moustache mustache
    niche panache pastiche psyche quiche ruche schottische seiche synecdoche
    tranche troche"""
)

# -uses after a consonant, e or i is the plural of -us (`statuses`,
# `bonuses`, `radiuses`) unless the word is one of these in -use. From the
# dictionary's 92 such words, less the compounds of these with a prefix that
# nobody writes (`preperuse`). After a, o or u (`causes`, `houses`) the rules
# already read -use.
_USE_NOUNS = _words(
    """abuse accuse amuse bemuse chartreuse confuse contuse cruse danseuse
    defuse diffuse disabuse disuse effuse enthuse excuse fuse hypotenuse infuse
    masseuse misuse muse obtuse overuse perfuse peruse profuse recluse recuse
    refuse reuse ruse suffuse transfuse"""
)

# -us after a consonant is a singular (`status`, `bonus`, `campus`, `nexus`:
# the dictionary has 1,144 of them, and new ones are coined in Latin) unless
# what is before the s is one of these nouns in -u, which are few. From the
# dictionary's 216 words in consonant + u, the ones in use; `haiku`,
# `sudoku`, `shiatsu`, `tiramisu` and the abbreviations are not in it and
# were added. The words in -ou and -eu are here because the rules take -ous
# for an adjective with one form.
_U_NOUNS = _words(
    """babu coypu ecru emu fichu flu fugu gnu guru haiku impromptu jujitsu juju
    kudu kudzu menu ormolu parvenu quipu sadhu seppuku shiatsu snafu sudoku tabu
    tiramisu tofu tutu zaibatsu zebu
    adieu bayou caribou marabou milieu sou
    cpu ecu gpu sku"""
)

# -is: -sis, -xis and -tis are singular (`analysis`, `axis`, `arthritis`:
# 2,997 of the dictionary's 3,305 words in -is), and so are the words of
# `_IS_NOUNS`; any other is the plural of a word in -i (`kpis`, `uris`), of
# which the dictionary has 952. These are the words in -si, -xi and -ti,
# which the first rule would take for singulars, with the common words in -i
# for the record. From the dictionary's words in -i, the ones in use, with
# newer words and abbreviations.
_I_NOUNS = _words(
    """alibi alkali bikini bonsai borzoi chai chili corgi deli effendi emoji
    envoi haji hajji jedi khaki kiwi koi lanai lei macaroni maharani martini
    maxi midi mini okapi origami panini pastrami pepperoni rabbi rani safari
    salami samurai sari semi sensei ski sushi swami tahini tipi tsunami wasabi
    wiki yogi zucchini
    chapati coati confetti dhoti graffiti mufti spaghetti taxi wapiti yeti
    chi phi pi psi xi
    api cli gui kpi roi ui uri wifi"""
)

# Singular nouns in -is.
#
# The first group has its plural in -es by a change of the ending (-sis to
# -ses, -xis to -xes), so that the plural can be read back: without the
# word, -oses is the plural of -ose (`purposes`, `doses`) and -yses of -yse.
# `basis`, `axis` and `ellipsis` are in `_FORMS`, their plurals being those
# of another word too. From the dictionary's 2,232 words in -sis and -xis,
# the ones in use outside medicine.
#
# The second group is the singular words in -is that do not end in -sis,
# -xis or -tis; they add -es (`pelvises`). An -ises that is not the plural of
# one of these, or of a word in -itis, is the plural of -ise (`franchises`,
# `enterprises`, `exercises`). From the dictionary's 308 such words.
_IS_NOUNS = _words(
    """analysis antithesis apotheosis catalysis catharsis cirrhosis crisis
    diagnosis dialysis electrolysis emphasis fibrosis genesis hydrolysis
    hypnosis hypothesis meiosis metamorphosis metastasis mitosis necrosis
    nemesis neurosis oasis osmosis osteoporosis paralysis parenthesis
    photosynthesis praxis prognosis prosthesis psychosis sclerosis sepsis stasis
    stenosis symbiosis synopsis synthesis thesis thrombosis tuberculosis

    acropolis aegis ambergris cannabis chrysalis clitoris cosmopolis dais dermis
    digitalis ephemeris epidermis haggis hubris ibis iris loris mantis marquis
    megalopolis metropolis necropolis glottis pelvis penis portcullis proboscis
    propolis pubis syphilis trellis verdigris"""
)

# A consonant + -ies is the plural of -y (`categories`, `hierarchies`,
# `daisies`) unless the word is one of these in -ie. The dictionary has 451
# words in consonant + ie, most of them Scots diminutives with a twin in -y;
# these are the ones in use, with the newer words (`selfie`, `hoodie`,
# `smoothie`, `newbie`) that it does not have.
_IE_NOUNS = _words(
    """aerie auntie baggie beanie belie bestie biggie birdie bogie bookie boogie
    bourgeoisie brasserie brownie budgie cabbie caddie calorie camaraderie
    charlie collie cookie coolie coterie cutie dearie die dogie doggie eyrie
    foodie freebie genie gillie girlie goalie goodie groupie hankie hippie
    hoagie homie hoodie indie junkie kelpie kiddie laddie lassie lie lingerie
    loonie magpie meanie menagerie movie necktie newbie nightie oldie onesie
    outlie overlie pantie patisserie pie pinkie pixie potpie prairie quickie
    reverie rookie roomie rotisserie scrunchie selfie sharpie shortie smoothie
    softie sortie stogie sweetie talkie techie tie toonie townie underlie untie
    valkyrie veggie vie walkie wedgie weenie yuppie zombie"""
)

# -men is the plural of -man (`salesmen`, `women`) unless the word is one of
# these, or ends in one of the longer ones (`kilolumen`). From the
# dictionary's words in -men that have no twin in -man.
_MEN_NOUNS = _words(
    """abdomen acumen albumen amen bitumen catechumen cerumen cyclamen dolmen
    examen flamen foramen gravamen hymen legumen lumen nomen numen omen putamen
    ramen regimen rumen semen specimen stamen tegmen"""
)
_MEN_ENDINGS = (
    "abdomen",
    "albumen",
    "bitumen",
    "lumen",
    "nomen",
    "regimen",
    "specimen",
)

# -ics is the plural of -ic (`metrics`, `topics`, `statistics`, `schematics`)
# unless the word names a field of work, which has one form: these, and any
# word that ends like one of `_ICS_ENDINGS` (`macroeconomics`, `geophysics`).
_ICS_NOUNS = _words(
    """acoustics aerobics aerodynamics athletics bioinformatics ethics genetics
    gymnastics informatics kinematics kinetics linguistics logistics mathematics
    optics politics robotics semantics telematics thermodynamics"""
)
_ICS_ENDINGS = ("iatrics", "nautics", "nomics", "physics", "tronics")

# -gas is the plural of -ga (`sagas`, `yogas`, `omegas`) unless the word is a
# gas, and -alias the plural of -alia (`regalias`) unless it is `alias`; the
# rules take every one for a gas and an alias.
_GASES = _words("alias gas biogas syngas teargas")

# The rules also inflect pronouns and verbs (`us` to `me`, `is` to `are`,
# `this` to `these`). A table or alias spelled like one is a name, not that
# word, and keeps its form.
_NOT_NOUNS = _words(
    """i we me us he she they them myself ourselves yourself yourselves itself
    herself himself themself themselves is are was were has have this these
    that those my our its their his her hers ours theirs yours thou you"""
)


def _is_plural(noun: str) -> str:
    """The plural of a singular noun in -is."""
    return f"{noun[:-2]}es" if noun.endswith(("sis", "xis")) else f"{noun}es"


_SINGULAR: dict[str, str] = {}
_PLURAL: dict[str, str] = {}
_SINGULARS: dict[str, list[str]] = {}
_PLURALS: dict[str, tuple[str, ...]] = {}
for _one, *_many in (*_FORMS, *((noun, _is_plural(noun)) for noun in _IS_NOUNS)):
    _SINGULAR.setdefault(_one, _one)
    _PLURAL.setdefault(_one, _many[0])
    _PLURALS[_one] = tuple(dict.fromkeys(_many))
    for _form in _many:
        _SINGULAR.setdefault(_form, _one)
        _PLURAL.setdefault(_form, _form)
        _SINGULARS.setdefault(_form, []).append(_one)

_CONSONANT_IES = re.compile(r"[^aeiou]ies$")


def _one_form(noun: str) -> bool:
    """Whether `noun` has one form for one and for many (`sheep`, `series`,
    `subspecies`, `biceps`, `economics`, and `userdata` as `data`)."""
    return (
        noun.endswith(("data", "species", "ceps", *_ICS_ENDINGS))
        or noun in _ICS_NOUNS
        or bool(_RULES.singular(noun) == noun == _RULES.plural(noun))
    )


def _singular(noun: str) -> str:
    """The singular of a lower-case word; a singular is returned as it is."""
    if noun in _SINGULAR:
        return _SINGULAR[noun]
    stem = noun[:-1]
    # The plural of a listed word: the list is of singulars, so what is
    # before the s is looked up.
    if noun.endswith("s") and (
        stem in _I_NOUNS
        or stem in _U_NOUNS
        or stem in _IE_NOUNS
        or stem in _CHE_NOUNS
        or stem in _USE_NOUNS
    ):
        return stem
    if _one_form(noun):
        return noun
    if noun.endswith("itises"):
        return noun[:-2]
    if noun.endswith("lyses"):
        return f"{noun[:-2]}is"
    if noun.endswith("is"):
        return noun if noun.endswith(("sis", "xis", "tis")) else stem
    if _CONSONANT_IES.search(noun):
        return f"{noun[:-3]}y"
    if noun.endswith("men") and not noun.endswith("women"):
        if noun in _MEN_NOUNS or noun.endswith(_MEN_ENDINGS):
            return noun
    if noun.endswith(("gas", "alias")) and noun not in _GASES:
        return stem
    # A one-letter alias `s` is not a plural with nothing before the s.
    return _RULES.singular(noun) or noun


def _plural(noun: str) -> str:
    """The plural of a lower-case word; a plural is returned as it is."""
    if noun in _PLURAL:
        return _PLURAL[noun]
    if _one_form(noun) or _singular(noun) != noun:
        return noun
    if noun.endswith("is"):
        return _is_plural(noun)
    if noun.endswith(("ey", "men")) or noun in _U_NOUNS or noun in _I_NOUNS:
        return f"{noun}s"
    return _RULES.plural(noun)


def _cased(form: str, like: str) -> str:
    """`form` in the case of `like`, letter for letter; what is past the end
    of `like` follows its last letter."""
    if like.islower():
        return form
    return "".join(
        char.upper() if like[min(i, len(like) - 1)].isupper() else char
        for i, char in enumerate(form)
    )


def _each(word: str, forms: Callable[[str], tuple[str, ...]]) -> tuple[str, ...]:
    """`forms` of the last snake_case part of `word`, each put back in its
    place and case, without repeats."""
    head, sep, noun = word.rpartition("_")
    lower = noun.lower()
    if not lower or lower in _NOT_NOUNS:
        return (word,)
    return tuple(
        dict.fromkeys(f"{head}{sep}{_cased(form, noun)}" for form in forms(lower))
    )


def _singulars(noun: str) -> tuple[str, ...]:
    return (_singular(noun), *_SINGULARS.get(noun, ()))


def _plurals(noun: str) -> tuple[str, ...]:
    return (
        _plural(noun),
        *(
            form
            for one in _singulars(noun)
            for form in _PLURALS.get(one, (_plural(one),))
        ),
    )


@lru_cache(maxsize=1000)
def singular_forms(word: str) -> tuple[str, ...]:
    """Every singular `word` may be the plural of, the usual one first:
    `users` → `("user",)`, `bases` → `("base", "basis")`, `data` →
    `("data", "datum")`. A singular gives itself."""
    return _each(word, _singulars)


@lru_cache(maxsize=1000)
def plural_forms(word: str) -> tuple[str, ...]:
    """Every accepted plural of `word`, the usual one first: `user` →
    `("users",)`, `index` → `("indices", "indexes")`. A plural gives itself
    first, then the other plurals of its singular."""
    return _each(word, _plurals)


def singularize(word: str) -> str:
    """The singular of a table or key name: `users` → `user`, `categories` →
    `category`, `people` → `person`. A singular is returned as it is
    (`status`, `analysis`, `address`)."""
    return singular_forms(word)[0]


def pluralize(word: str) -> str:
    """The plural of a table or key name: `user` → `users`, `person` →
    `people`, `order_item` → `order_items`. A plural is returned as it is."""
    return plural_forms(word)[0]
