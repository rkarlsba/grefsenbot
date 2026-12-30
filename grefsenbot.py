#!/usr/bin/env python3

# Dokumentasjon
#
# Se README.md

import argparse
import asyncio
import hashlib
import importlib.util
import json
import logging
import logging.handlers
import random
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from meshcore import MeshCore, EventType

CONFIG_FILENAME = "grefsenbot_config.py"

# Searched in order when --config is not given; the first existing file wins.
CONFIG_SEARCH_PATHS = (
    Path(__file__).resolve().parent / CONFIG_FILENAME,
    Path("~/.config/grefsenbot").expanduser() / CONFIG_FILENAME,
    Path("/usr/local/etc") / CONFIG_FILENAME,
    Path("/etc") / CONFIG_FILENAME,
)

# Populated from the config file by load_config().
USER_AGENT = None
HOST = None
PORT = None
LOCAL_TIMEZONE = None
CHANNELS = {}
# Path hash size in bytes (1-3). None leaves the radio's setting untouched.
PATH_HASH_SIZE = None
# Node name shown in contact lists. None leaves the radio's name untouched.
ADVERT_NAME = None
ADVERT_ON_STARTUP = True
# True floods the advert through the mesh; False reaches direct neighbours only.
ADVERT_FLOOD = True
# Hours between periodic adverts. None or 0 disables periodic adverts.
ADVERT_INTERVAL_HOURS = 12
# File logging. LOG_DIR None disables all log files.
LOG_DIR = "~/.local/state/grefsenbot"
LOG_LEVEL = "INFO"
LOG_SYSTEM = True
LOG_CHANNELS = True
LOG_DIRECT = True
# Bot-side contact list (JSON). None disables it.
CONTACTS_FILE = "~/.local/state/grefsenbot/contacts.json"

logger = logging.getLogger("grefsenbot")


def find_config():
    for config_path in CONFIG_SEARCH_PATHS:
        if config_path.is_file():
            return config_path

    sys.exit(
        "Fann ingen konfigurasjonsfil. Leita etter:\n  "
        + "\n  ".join(str(path) for path in CONFIG_SEARCH_PATHS)
    )


def channel_slots(channels):
    """Map a plain list of channel names to radio slots.

    "Public" always uses slot 0, which is never reconfigured. Hashtag channels
    get slots 1, 2, ... in list order. A dict {slot: name} is accepted as-is.
    """
    if isinstance(channels, dict):
        return dict(channels)

    slots = {}
    next_slot = 1

    for name in channels:
        if name.casefold() == "public":
            slots[0] = "Public"
        elif name.startswith("#"):
            if name in slots.values():
                continue
            slots[next_slot] = name
            next_slot += 1
        else:
            sys.exit(
                f"Ugyldig kanal {name!r} i CHANNELS: berre \"Public\" og "
                "#hashtag-kanalar er støtta"
            )

    return dict(sorted(slots.items()))


def load_config(config_path=None):
    global USER_AGENT, HOST, PORT, LOCAL_TIMEZONE, CHANNELS, PATH_HASH_SIZE
    global ADVERT_NAME, ADVERT_ON_STARTUP, ADVERT_FLOOD, ADVERT_INTERVAL_HOURS
    global LOG_DIR, LOG_LEVEL, LOG_SYSTEM, LOG_CHANNELS, LOG_DIRECT
    global CONTACTS_FILE

    if config_path is None:
        config_path = find_config()

    config_path = Path(config_path).expanduser()
    spec = importlib.util.spec_from_file_location(
        "grefsenbot_config",
        config_path,
    )
    if spec is None or not config_path.is_file():
        sys.exit(f"Fann ikkje konfigurasjonsfila {config_path}")

    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)

    USER_AGENT = config.USER_AGENT
    HOST = config.HOST
    PORT = config.PORT
    LOCAL_TIMEZONE = config.LOCAL_TIMEZONE
    CHANNELS = channel_slots(config.CHANNELS)
    PATH_HASH_SIZE = getattr(config, "PATH_HASH_SIZE", None)
    ADVERT_NAME = getattr(config, "ADVERT_NAME", ADVERT_NAME)
    ADVERT_ON_STARTUP = getattr(config, "ADVERT_ON_STARTUP", ADVERT_ON_STARTUP)
    ADVERT_FLOOD = getattr(config, "ADVERT_FLOOD", ADVERT_FLOOD)
    ADVERT_INTERVAL_HOURS = getattr(
        config,
        "ADVERT_INTERVAL_HOURS",
        ADVERT_INTERVAL_HOURS,
    )
    LOG_DIR = getattr(config, "LOG_DIR", LOG_DIR)
    LOG_LEVEL = getattr(config, "LOG_LEVEL", LOG_LEVEL)
    LOG_SYSTEM = getattr(config, "LOG_SYSTEM", LOG_SYSTEM)
    LOG_CHANNELS = getattr(config, "LOG_CHANNELS", LOG_CHANNELS)
    LOG_DIRECT = getattr(config, "LOG_DIRECT", LOG_DIRECT)
    CONTACTS_FILE = getattr(config, "CONTACTS_FILE", CONTACTS_FILE)

    configure_file_logging()

    logger.info("Brukar konfigurasjonsfila %s", config_path)

def configure_logging():
    parser = argparse.ArgumentParser(description="Grefsenbot")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Vis loggmeldingar i terminalen",
    )
    parser.add_argument(
        "--no-syslog",
        action="store_true",
        help="Ikkje send loggmeldingar til syslog",
    )
    parser.add_argument(
        "-c",
        "--config",
        help="Konfigurasjonsfil (standard: første av "
        + ", ".join(str(path) for path in CONFIG_SEARCH_PATHS)
        + ")",
    )
    coordinate_options = parser.add_mutually_exclusive_group()
    coordinate_options.add_argument(
        "--coords",
        dest="show_coords",
        action="store_true",
        help="Vis koordinater i værmeldinger (standard)",
    )
    coordinate_options.add_argument(
        "--no-coords",
        dest="show_coords",
        action="store_false",
        help="Ikke vis koordinater i værmeldinger",
    )
    coordinate_formats = parser.add_mutually_exclusive_group()
    coordinate_formats.add_argument(
        "--dms",
        dest="coordinate_format",
        action="store_const",
        const="dms",
        help="Vis koordinater i grader, minutter og sekunder",
    )
    coordinate_formats.add_argument(
        "--dd",
        dest="coordinate_format",
        action="store_const",
        const="dd",
        help="Vis koordinater i desimalgrader (standard)",
    )
    coordinate_formats.add_argument(
        "--dd-with-comma",
        dest="coordinate_format",
        action="store_const",
        const="dd_comma",
        help="Vis koordinater i desimalgrader med desimalkomma der "
        "språket brukar det",
    )
    parser.set_defaults(show_coords=True, coordinate_format="dd")
    args = parser.parse_args()

    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        "grefsenbot[%(process)d] %(levelname)s: %(message)s"
    )

    if not args.no_syslog:
        # macOS brukar vanlegvis /var/run/syslog, Linux ofte /dev/log.
        syslog_addresses = (
            "/dev/log",
            "/var/run/syslog",
        )

        for address in syslog_addresses:
            try:
                handler = logging.handlers.SysLogHandler(address=address)
                handler.setLevel(logging.DEBUG)
                handler.setFormatter(formatter)
                logger.addHandler(handler)
                break
            except OSError:
                continue
        else:
            print(
                "Kunne ikkje opprette syslog-handterar; "
                "prøvde /var/run/syslog og /dev/log.",
                file=sys.stderr,
            )

    if args.verbose:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(logging.DEBUG)
        console_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
        )
        logger.addHandler(console_handler)

    return args


def configure_file_logging():
    if not LOG_DIR:
        return

    log_dir = Path(LOG_DIR).expanduser()
    log_dir.mkdir(parents=True, exist_ok=True)

    level = logging.getLevelName(str(LOG_LEVEL).upper())
    if not isinstance(level, int):
        raise ValueError(f"Ugyldig LOG_LEVEL: {LOG_LEVEL!r}")

    def file_handler(filename, fmt):
        # WatchedFileHandler reopens the file after logrotate moves it.
        handler = logging.handlers.WatchedFileHandler(
            log_dir / filename,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(fmt))
        return handler

    if LOG_SYSTEM:
        handler = file_handler(
            "system.log",
            "%(asctime)s [%(process)d] %(levelname)s: %(message)s",
        )
        handler.setLevel(level)
        logger.addHandler(handler)


# Traffic logs: one file per channel or DM peer under {LOG_DIR}/chat/.
# These loggers write only to their own files, never to syslog/console.
chat_loggers = {}


def chat_log_filename(name: str, is_channel: bool) -> str:
    name = unicodedata.normalize("NFC", name).strip().casefold()
    if not is_channel:
        # Keep DM files from clashing with "#channel" files.
        name = name.lstrip("#")
    name = re.sub(r"[^\w#.+-]+", "_", name).strip("._") or "unknown"
    return f"{name}.log"


def chat_log(name: str, is_channel: bool, message: str, *log_args):
    if not LOG_DIR or not (LOG_CHANNELS if is_channel else LOG_DIRECT):
        return

    filename = chat_log_filename(name, is_channel)
    chat_logger = chat_loggers.get(filename)

    if chat_logger is None:
        chat_dir = Path(LOG_DIR).expanduser() / "chat"
        chat_dir.mkdir(parents=True, exist_ok=True)
        chat_logger = logging.getLogger(f"grefsenbot.chat.{filename}")
        chat_logger.setLevel(logging.INFO)
        chat_logger.propagate = False
        handler = logging.handlers.WatchedFileHandler(
            chat_dir / filename,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        chat_logger.addHandler(handler)
        chat_loggers[filename] = chat_logger

    chat_logger.info(message, *log_args)


# ----------------------------------------------------------------------
# Kontaktliste
# ----------------------------------------------------------------------

# Keyed by full public key (hex). Unlike the radio's own contact table this
# has no size limit and survives restarts when CONTACTS_FILE is set.
contacts = {}


def load_contacts():
    if not CONTACTS_FILE:
        return

    path = Path(CONTACTS_FILE).expanduser()
    if not path.is_file():
        return

    try:
        contacts.update(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        logger.exception("Kunne ikkje lese kontaktlista %s", path)
        return

    logger.info("Lasta %d kontaktar frå %s", len(contacts), path)


def save_contacts():
    if not CONTACTS_FILE:
        return

    path = Path(CONTACTS_FILE).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")

    try:
        tmp_path.write_text(
            json.dumps(contacts, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(path)
    except OSError:
        logger.exception("Kunne ikkje skrive kontaktlista %s", path)


def remember_contact(contact) -> bool:
    """Merge a contact into the list. Returns True if anything changed."""
    public_key = contact.get("public_key") if contact else None
    if not public_key:
        return False

    known = contacts.get(public_key, {})
    merged = {**known, **contact}
    merged.setdefault("first_seen", int(datetime.now().timestamp()))

    if merged == known:
        return False

    if not known:
        logger.info(
            "Ny kontakt: %r [%s]",
            merged.get("adv_name"),
            public_key[:12],
        )

    contacts[public_key] = merged
    return True


def find_contact_by_prefix(prefix: str):
    prefix = prefix.lower()
    for public_key, contact in contacts.items():
        if public_key.startswith(prefix):
            return contact
    return None

# ----------------------------------------------------------------------
# Korttidshukommelse
# ----------------------------------------------------------------------

AI_CONTEXT_MESSAGES = 6

channel_history = defaultdict(
    lambda: deque(maxlen=AI_CONTEXT_MESSAGES)
)


# ----------------------------------------------------------------------
# Språk
# ----------------------------------------------------------------------

def normalize_command_text(text: str):
    transliterated = text.casefold().translate(
        str.maketrans({
            "ð": "d",
            "þ": "th",
            "æ": "ae",
            "ø": "o",
            "ł": "l",
            "ß": "ss",
        })
    )
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", transliterated)
        if not unicodedata.combining(character)
    )


def lookup_command_word(word: str, command_words: dict):
    normalized_word = normalize_command_text(word)
    for known_word, language in command_words.items():
        if normalize_command_text(known_word) == normalized_word:
            return language
    return None


WEATHER_WORDS = {
    # Generell
    "w": "en",

    # Nynorsk, konservativ
    "ver": "nn",
    "vêr": "nn",
    "veret": "nn",
    "vêret": "nn",

    # Norsk bokmål
    "vær": "no",
    "været": "no",

    # Svensk
    "väder": "sv",
    "vädret": "sv",

    # Dansk
    "vejr": "da",
    "vejret": "da",

    # Islandsk
    "veður": "is",
    "veðrið": "is",

    # Engelsk
    "weather": "en",

    # Scots
    "wather": "sco",
    "wether": "sco",

    # Tysk
    "wetter": "de",

    # Nederlandsk
    "weer": "nl",

    # Polsk
    "pogoda": "pl",
    "pogodę": "pl",

    # Finsk
    "saa": "fi",
    "saatila": "fi",
    "sää": "fi",
    "säätila": "fi",
}


NO_LOCATION = {
    "nn": "Det kjem heilt an på kvar du er.",
    "no": "Det avhenger helt av hvor du er.",
    "sv": "Det beror helt på var du är.",
    "da": "Det afhænger helt af, hvor du er.",
    "is": "Það fer algjörlega eftir því hvar þú ert.",
    "en": "That depends entirely on where you are.",
    "sco": "That aw depends whaur ye are.",
    "de": "Das hängt ganz davon ab, wo du bist.",
    "nl": "Dat hangt er helemaal vanaf waar je bent.",
    "pl": "To zależy całkowicie od tego, gdzie jesteś.",
    "fi": "Se riippuu täysin siitä, missä olet.",
}


WEATHER_SYMBOLS = {
    "clearsky": {
        "nn": "klårt",
        "no": "klart",
        "sv": "klart",
        "da": "klart",
        "is": "heiðskírt",
        "en": "clear",
        "sco": "clear",
        "de": "klar",
        "nl": "helder",
        "pl": "bezchmurnie",
        "fi": "selkeää",
    },

    "fair": {
        "nn": "fint vêr",
        "no": "fint vær",
        "sv": "fint väder",
        "da": "fint vejr",
        "is": "gott veður",
        "en": "nice weather",
        "sco": "bonnie weather",
        "de": "schönes Wetter",
        "nl": "mooi weer",
        "pl": "ładna pogoda",
        "fi": "hyvä sää",
    },

    "partlycloudy": {
        "nn": "delvis skya",
        "no": "delvis skyet",
        "sv": "lite molnigt",
        "da": "lidt skyet",
        "is": "smáskýjað",
        "en": "a bit cloudy",
        "sco": "a wee bit cloodie",
        "de": "etwas bewölkt",
        "nl": "een beetje bewolkt",
        "pl": "trochę pochmurno",
        "fi": "vähän pilvistä",
    },

    "cloudy": {
        "nn": "overskya",
        "no": "overskyet",
        "sv": "mulet",
        "da": "overskyet",
        "is": "skýjað",
        "en": "cloudy",
        "sco": "cloodie",
        "de": "bewölkt",
        "nl": "bewolkt",
        "pl": "pochmurno",
        "fi": "pilvistä",
    },

    "fog": {
        "nn": "skodde",
        "no": "tåke",
        "sv": "dimma",
        "da": "tåge",
        "is": "þoka",
        "en": "foggy",
        "sco": "haar",
        "de": "neblig",
        "nl": "mistig",
        "pl": "mglisto",
        "fi": "sumuista",
    },

    "rain": {
        "nn": "regnvêr",
        "no": "regnvær",
        "sv": "regnigt",
        "da": "regnvejr",
        "is": "rigning",
        "en": "rainy",
        "sco": "rainy",
        "de": "regnerisch",
        "nl": "regenachtig",
        "pl": "deszczowo",
        "fi": "sateista",
    },

    "lightrain": {
        "nn": "småregn",
        "no": "småregn",
        "sv": "småregn",
        "da": "småregn",
        "is": "smárigning",
        "en": "a bit of rain",
        "sco": "a wee bit o rain",
        "de": "ein bisschen Regen",
        "nl": "een beetje regen",
        "pl": "trochę deszczu",
        "fi": "vähän sadetta",
    },

    "heavyrain": {
        "nn": "pissregn (eller Bergen)",
        "no": "pissregn (eller Bergen)",
        "sv": "ösregn (eller Bergen)",
        "da": "øsregn (eller Bergen)",
        "is": "hellirigning (eða Bergen)",
        "en": "pouring rain (or Bergen)",
        "sco": "pishin doon (or Bergen)",
        "de": "strömender Regen (oder Bergen)",
        "nl": "stortregen (of Bergen)",
        "pl": "ulewa (albo Bergen)",
        "fi": "kaatosade (tai Bergen)",
    },

    "sleet": {
        "nn": "sludd",
        "no": "sludd",
        "sv": "snöblandat regn",
        "da": "slud",
        "is": "slydda",
        "en": "sleet",
        "sco": "sleet",
        "de": "Schneeregen",
        "nl": "natte sneeuw",
        "pl": "deszcz ze śniegiem",
        "fi": "räntää",
    },

    "snow": {
        "nn": "snø",
        "no": "snø",
        "sv": "snö",
        "da": "sne",
        "is": "snjór",
        "en": "snow",
        "sco": "snaw",
        "de": "Schnee",
        "nl": "sneeuw",
        "pl": "śnieg",
        "fi": "lunta",
    },
}

# MET-kodane har fleire variantar enn dei omsette grunnvilkåra under.
WEATHER_SYMBOL_ALIASES = {
    "lightrainshowers": "lightrain",
    "rainshowers": "rain",
    "heavyrainshowers": "heavyrain",
    "lightrainshowersandthunder": "lightrain",
    "rainshowersandthunder": "rain",
    "heavyrainshowersandthunder": "heavyrain",
    "lightrainandthunder": "lightrain",
    "rainandthunder": "rain",
    "heavyrainandthunder": "heavyrain",
    "lightsleetshowers": "sleet",
    "sleetshowers": "sleet",
    "heavysleetshowers": "sleet",
    "lightssleetshowersandthunder": "sleet",
    "lightsleetshowersandthunder": "sleet",
    "sleetshowersandthunder": "sleet",
    "heavysleetshowersandthunder": "sleet",
    "lightsleet": "sleet",
    "heavysleet": "sleet",
    "lightsleetandthunder": "sleet",
    "sleetandthunder": "sleet",
    "heavysleetandthunder": "sleet",
    "lightsnowshowers": "snow",
    "snowshowers": "snow",
    "heavysnowshowers": "snow",
    "lightssnowshowersandthunder": "snow",
    "lightsnowshowersandthunder": "snow",
    "snowshowersandthunder": "snow",
    "heavysnowshowersandthunder": "snow",
    "lightsnow": "snow",
    "heavysnow": "snow",
    "lightsnowandthunder": "snow",
    "snowandthunder": "snow",
    "heavysnowandthunder": "snow",
}

WEATHER_ICONS = {
    "clearsky": "☀️",
    "fair": "🌤️",
    "partlycloudy": "⛅",
    "cloudy": "☁️",
    "fog": "🌫️",
    "rain": "🌧️",
    "lightrain": "🌦️",
    "heavyrain": "🌧️",
    "sleet": "🌨️",
    "snow": "❄️",
}

COORDINATE_LABELS = {
    "nn": "koordinatar",
    "no": "koordinater",
    "sv": "koordinater",
    "da": "koordinater",
    "is": "hnit",
    "en": "coordinates",
    "sco": "coordinates",
    "de": "Koordinaten",
    "nl": "coördinaten",
    "pl": "współrzędne",
    "fi": "koordinaatit",
}

DMS_DIRECTIONS = {
    "nn": ("N", "S", "A", "V"),
    "no": ("N", "S", "Ø", "V"),
    "sv": ("N", "S", "Ö", "V"),
    "da": ("N", "S", "E", "W"),
    "is": ("N", "S", "A", "V"),
    "de": ("N", "S", "O", "W"),
    "nl": ("N", "Z", "O", "W"),
}


# ----------------------------------------------------------------------
# Stedsvise visdomsord
# ----------------------------------------------------------------------

PLACE_QUIPS = {
    "bergen": [
        "Paraply er bekledning, ikke tilbehør.",
    ],
    "drammen": [
        "Bedre med en dram i timen enn en time i Drammen.",
    ],
    "kongsvinger": [
        "Flytt til byen!",
    ],
    "nesoddtangen": [
        "Nesoddtangsppikken!",
    ],
    "stokke": [
        "Du kunne jo valgt et bedre sted.",
    ],
}


def place_quip(place: str):
    if not place:
        return None

    key = place.strip().casefold()
    quips = PLACE_QUIPS.get(key)

    if quips:
        return quips[0]

    first = re.split(r"[,\s]+", key, maxsplit=1)[0]
    quips = PLACE_QUIPS.get(first)

    if not quips:
        return None

    return quips[0]


# ----------------------------------------------------------------------
# Kallenamn på stader
# ----------------------------------------------------------------------

PLACE_NICKNAMES = {
    "barteby": "Trondheim",
    "freksta": "Fredrikstad",
    "frekksta": "Fredrikstad",
    "frekstad": "Fredrikstad",
    "frekkstad": "Fredrikstad",
    "vinger": "Kongsvinger",
}


def resolve_place_nickname(place):
    if not place:
        return place

    name, sep, rest = place.partition(",")
    real_name = PLACE_NICKNAMES.get(name.strip().casefold())

    if real_name is None:
        return place

    return real_name + sep + rest
# ----------------------------------------------------------------------

KICK_WORDS = {
    "spark": "no",
    "spark-ut": "nn",
    "sparka": "sv",
    "los": "da",
    "sparkaðu": "is",
    "kick": "en",
    "skelp": "sco",
    "tritt": "de",
    "schop": "nl",
    "kopnij": "pl",
    "potkaise": "fi",
}


KICK_REPLIES = {
    "nn": "Sparkar {target} i ræva. 🥾",
    "no": "Sparker {target} i ræva. 🥾",
    "sv": "Sparkar {target} i röven. 🥾",
    "da": "Sparker {target} bagi. 🥾",
    "is": "Sparka {target} í rassinn. 🥾",
    "en": "Kicks {target} in the arse. 🥾",
    "sco": "Gies {target} a boot up the erse. 🥾",
    "de": "Tritt {target} in den Hintern. 🥾",
    "nl": "Schopt {target} onder z'n kont. 🥾",
    "pl": "Kopie {target} w tyłek. 🥾",
    "fi": "Potkaisee käyttäjää {target} persuksille. 🥾",
}


KICK_MISSING = {
    "nn": "Kven då? Eg er ein bot, ikkje tankelesar.",
    "no": "Hvem da? Jeg er en bot, ikke tankeleser.",
    "sv": "Vem då? Jag är en bot, inte tankeläsare.",
    "da": "Hvem? Jeg er en bot, ikke tankelæser.",
    "is": "Hvern þá? Ég er vélmenni, ekki hugsanalesari.",
    "en": "Who? I'm a bot, not a mind reader.",
    "sco": "Wha? Ah'm a bot, no a mind reader.",
    "de": "Wen denn? Ich bin ein Bot, kein Gedankenleser.",
    "nl": "Wie dan? Ik ben een bot, geen gedachtenlezer.",
    "pl": "Kogo? Jestem botem, nie czytam w myślach.",
    "fi": "Ketä? Olen botti, en ajatustenlukija.",
}


def kick_request(command: str):
    """
    Gjenkjenner sparkekommando og returnerer:
        (is_kick, target, language)
    """

    words = command.strip().split(maxsplit=1)

    if not words:
        return False, None, None

    language = lookup_command_word(words[0], KICK_WORDS)

    if language is None:
        return False, None, None

    if len(words) == 1:
        return True, None, language

    target = words[1].strip()
    return True, target or None, language


# ----------------------------------------------------------------------
# Kjeldekode / source
# ----------------------------------------------------------------------

SOURCE_WORDS = {
    # Norsk bokmål og dansk (same stavemåte)
    "kilde": "no",
    "kildekode": "no",

    # Nynorsk
    "kjelde": "nn",
    "kjeldekode": "nn",

    # Svensk
    "kalla": "sv",
    "källkod": "sv",

    # Islandsk
    "heimild": "is",
    "frumkóði": "is",

    # Engelsk
    "source": "en",
    "sourcecode": "en",
    "source code": "en",

    # Scots
    "soorce": "sco",
    "soorcecode": "sco",
    "soorce code": "sco",

    # Tysk
    "quelle": "de",
    "quellcode": "de",

    # Nederlandsk
    "bron": "nl",
    "broncode": "nl",

    # Polsk
    "źródło": "pl",
    "zrodlo": "pl",
    "kod": "pl",

    # Finsk
    "lähde": "fi",
    "lähdekoodi": "fi",
}


SOURCE_REPLIES = {
    "nn": (
        "Kjeldekoden finn du på https://github.com/rkarlsba/grefsenbot "
        "– lisensen står i LICENSE.md."
    ),
    "no": (
        "Kildekoden finner du på https://github.com/rkarlsba/grefsenbot "
        "– lisensen står i LICENSE.md."
    ),
    "sv": (
        "Källkoden hittar du på https://github.com/rkarlsba/grefsenbot "
        "– licensen finns i LICENSE.md."
    ),
    "da": (
        "Kildekoden finder du på https://github.com/rkarlsba/grefsenbot "
        "– licensen står i LICENSE.md."
    ),
    "is": (
        "Frumkóðinn er á https://github.com/rkarlsba/grefsenbot "
        "– leyfið er í LICENSE.md."
    ),
    "en": (
        "The source code is at https://github.com/rkarlsba/grefsenbot "
        "– see LICENSE.md for the license."
    ),
    "sco": (
        "The soorce code is at https://github.com/rkarlsba/grefsenbot "
        "– the licence is in LICENSE.md."
    ),
    "de": (
        "Den Quellcode findest du unter https://github.com/rkarlsba/grefsenbot "
        "– die Lizenz steht in LICENSE.md."
    ),
    "nl": (
        "De broncode vind je op https://github.com/rkarlsba/grefsenbot "
        "– de licentie staat in LICENSE.md."
    ),
    "pl": (
        "Kod źródłowy znajdziesz na https://github.com/rkarlsba/grefsenbot "
        "– licencja jest w pliku LICENSE.md."
    ),
    "fi": (
        "Lähdekoodi löytyy osoitteesta https://github.com/rkarlsba/grefsenbot "
        "– lisenssi on tiedostossa LICENSE.md."
    ),
}


def source_request(command: str):
    """
    Gjenkjenner kjeldekode-kommando og returnerer:
        (is_source, language)
    """

    words = command.strip().split(maxsplit=1)

    if not words:
        return False, None

    if (
        len(words) > 1
        and normalize_command_text(words[0]) == "dansk"
        and normalize_command_text(words[1]) in {"kilde", "kildekode"}
    ):
        return True, "da"

    language = lookup_command_word(words[0], SOURCE_WORDS)

    if language is None:
        return False, None

    return True, language


# ----------------------------------------------------------------------
# MeshCore-kanaler
# ----------------------------------------------------------------------

def hashtag_secret(name: str) -> bytes:
    return hashlib.sha256(name.encode("utf-8")).digest()[:16]


# ----------------------------------------------------------------------
# Kommandoer
# ----------------------------------------------------------------------

BOT_NAMES = {"grefsenbot"}


def strip_bot_name(message: str):
    """Fjern «@namn», «@[namn]» eller «namn» (med valfri : eller ,) først."""

    for name in sorted(BOT_NAMES, key=len, reverse=True):
        match = re.match(
            rf"@?(?:\[{re.escape(name)}\]|{re.escape(name)})(?=[\s,:]|$)[\s,:]*",
            message,
            re.IGNORECASE,
        )
        if match:
            return message[match.end():]

    return None


def parse_command(message: str):
    """Komma som prefiks eller botnamnet aktiverer kommandoer."""

    message = message.strip()

    if message.startswith(","):
        command = message[1:].strip()
        return command or None

    rest = strip_bot_name(message)
    if rest is None:
        return None

    command = rest.strip().removeprefix(",").strip()
    return command or None


HELP_WORDS = {
    "hjelp": "no",
    "help": "en",
    "help in scots": "sco",
    "hjälp": "sv",
    "hjælp": "da",
    "hjálp": "is",
    "hilfe": "de",
    "hulp": "nl",
    "pomoc": "pl",
    "apua": "fi",
    "hjelp på nynorsk": "nn",
}


HELP_USAGE = {
    "nn": "Døme ,vêr Oslo i morgon; dato i dag|vekedag|om N dagar; ,spark-ut <namn>; ,kjelde; ,ping ,pang ,jalla",
    "no": "Eksempel: ,vær Oslo i morra (også i dag/ukedag/om N dager); ,spark <navn>; ,kilde; ,ping; ,pang; ,jalla; ,teisen",
    "sv": "Exempel ,väder Oslo imorgon; datum idag|veckodag|om N dagar; ,sparka <namn>; ,kalla; ,ping ,pang ,jalla",
    "da": "Eksempel ,vejr Oslo i morgen; dato i dag|ugedag|om N dage; ,los <navn>; ,dansk kilde; ,ping ,pang ,jalla",
    "is": "Dæmi ,veður Reykjavík á morgun; dagsetning í dag|vikudagur|eftir N daga; ,sparkaðu <nafn>; ,heimild; ,ping",
    "en": "Example ,weather Oslo tomorrow; date today|weekday|in N days; ,kick <name>; ,source; ,ping ,pang ,jalla",
    "sco": "Example ,wather Oslo tomorrow; date today|weekday|in N days; ,skelp <name>; ,soorce; ,ping ,pang ,jalla",
    "de": "Beispiel ,wetter Oslo morgen; Datum heute|Wochentag|in N Tagen; ,tritt <Name>; ,quelle; ,ping ,pang",
    "nl": "Voorbeeld ,weer Oslo morgen; datum vandaag|weekdag|over N dagen; ,schop <naam>; ,bron; ,ping ,pang",
    "pl": "Przykład ,pogoda Warszawa jutro; data dzisiaj|dzień tygodnia|za N dni; ,kopnij <nazwa>; ,źródło; ,ping",
    "fi": "Esim. ,sää Helsinki huomenna; päivä tänään|viikonpäivä|N päivän päästä; ,potkaise <nimi>; ,lähde; ,ping",
}


def help_messages(language="no"):
    return [HELP_USAGE.get(language, HELP_USAGE["en"])]


DM_CLUELESS_REPLIES = [
    "Aner ikke hva du snakker om.",                     # bokmål
    "Eg har ikkje peiling på kva du snakkar om.",       # nynorsk
    "Jag har ingen aning om vad du pratar om.",         # svensk
    "Jeg aner ikke, hvad du snakker om.",               # dansk
    "Ég hef ekki hugmynd um hvað þú ert að tala um.",   # islandsk
    "No idea what you're on about.",                    # engelsk
    "A hae nae idea whit ye're haverin aboot.",         # skotsk
    "Keine Ahnung, wovon du redest.",                   # tysk
    "Geen idee waar je het over hebt.",                 # nederlandsk
    "Nie mam pojęcia, o czym mówisz.",                  # polsk
    "Ei aavistustakaan, mistä puhut.",                  # finsk
]


# ----------------------------------------------------------------------
# Dato-/dagstolkning for værkommandoer
# ----------------------------------------------------------------------

WEEKDAYS = {
    # Norsk bokmål og nynorsk
    "mandag": 0,
    "måndag": 0,
    "tirsdag": 1,
    "tysdag": 1,
    "onsdag": 2,
    "onsdag": 2,
    "torsdag": 3,
    "fredag": 4,
    "lørdag": 5,
    "laurdag": 5,
    "søndag": 6,
    "sundag": 6,

    # Svensk og dansk
    "tisdag": 1,
    "onsdag": 2,
    "torsdag": 3,
    "lördag": 5,
    "söndag": 6,

    # Engelsk og Scots
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,

    # Islandsk
    "mánudagur": 0,
    "þriðjudagur": 1,
    "miðvikudagur": 2,
    "fimmtudagur": 3,
    "föstudagur": 4,
    "laugardagur": 5,
    "sunnudagur": 6,

    # Tysk
    "montag": 0,
    "dienstag": 1,
    "mittwoch": 2,
    "donnerstag": 3,
    "freitag": 4,
    "samstag": 5,
    "sonntag": 6,

    # Nederlandsk
    "maandag": 0,
    "dinsdag": 1,
    "woensdag": 2,
    "donderdag": 3,
    "vrijdag": 4,
    "zaterdag": 5,
    "zondag": 6,

    # Polsk
    "poniedziałek": 0,
    "wtorek": 1,
    "środa": 2,
    "czwartek": 3,
    "piątek": 4,
    "sobota": 5,
    "niedziela": 6,

    # Finsk
    "maanantai": 0,
    "tiistai": 1,
    "keskiviikko": 2,
    "torstai": 3,
    "perjantai": 4,
    "lauantai": 5,
    "sunnuntai": 6,
}


NUMBER_WORDS = {
    # Norsk, svensk, dansk
    "en": 1, "ei": 1, "ein": 1, "eitt": 1, "ett": 1, "et": 1,
    "to": 2, "två": 2, "tre": 3, "fire": 4, "fyra": 4, "fem": 5,
    "seks": 6, "sex": 6, "sju": 7, "syv": 7, "åtte": 8, "åtta": 8,
    "otte": 8, "ni": 9, "nio": 9, "ti": 10, "tio": 10, "elleve": 11,
    "elva": 11, "tolv": 12,
    # Engelsk
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12,
    # Tysk
    "eine": 1, "einer": 1, "einem": 1, "zwei": 2, "drei": 3, "vier": 4,
    "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9, "zehn": 10,
    "elf": 11, "zwölf": 12,
    # Nederlandsk
    "een": 1, "één": 1, "twee": 2, "drie": 3, "vijf": 5, "zes": 6,
    "zeven": 7, "negen": 9, "tien": 10, "twaalf": 12,
    # «Et par» o.l. regnes som 2
    "et par": 2, "etpar": 2, "eit par": 2, "ett par": 2, "ettpar": 2,
    "a couple of": 2, "couple of": 2, "a couple": 2,
    "ein paar": 2, "een paar": 2,
}

NUMBER_PATTERN = "(\\d+|" + "|".join(
    re.escape(word)
    for word in sorted(NUMBER_WORDS, key=len, reverse=True)
) + ")"


def parse_number(text: str) -> int:
    return int(text) if text.isdigit() else NUMBER_WORDS[text]


def parse_forecast_day(text: str):
    """
    Returnerer (stedsnavn, når). «når» er None (no), antall dager fram
    (int) eller en timedelta for timer fram.

    Eksempler:
        Oslo i dag
        Oslo i morgon
        Oslo i morra
        Oslo om 3 dagar
        Oslo om tre timer
        Oslo på fredag
        Oslo tomorrow
        Oslo in 3 days
        Oslo in 2 hours
        Oslo jutro
        Oslo huomenna
        Oslo á morgun
    """

    text = text.strip()
    folded = text.casefold()

    today_phrases = (
        "i dag", "idag",                  # norsk, svensk, dansk
        "today",                          # engelsk, Scots
        "heute",                          # tysk
        "vandaag",                        # nederlandsk
        "dzisiaj", "dziś",                # polsk
        "tänään",                         # finsk
        "í dag",                          # islandsk
    )

    for phrase in today_phrases:
        if folded.endswith(phrase):
            return text[:-len(phrase)].strip(" ,"), 0

    tomorrow_phrases = (
        "i morgon", "imorgon",            # nynorsk, svensk
        "i morgen", "i morra",            # bokmål, dansk
        "imorgen", "imorra",
        "tomorrow", "tmrw",               # engelsk, Scots
        "morgen",                         # tysk, nederlandsk
        "jutro",                          # polsk
        "huomenna",                       # finsk
        "á morgun", "a morgun",           # islandsk
    )

    for phrase in tomorrow_phrases:
        if folded.endswith(phrase):
            return text[:-len(phrase)].strip(" ,"), 1

    relative_hour_patterns = (
        # Norsk, svensk, dansk, engelsk, tysk, nederlandsk
        rf"\b(?:om|in|over)\s+{NUMBER_PATTERN}\s*"
        r"(?:timer|timar|timmar|timmer|timme|time|stunden|stunde|uur|"
        r"hours?|hrs?|h|t)\s*$",

        # Islandsk: eftir 3 klukkustundir / tíma
        r"\beftir\s+(\d+)\s+(?:klukkustund(?:ir)?|klst\.?|tíma)\s*$",

        # Polsk: za 3 godziny / godzin / godzinę
        r"\bza\s+(\d+)\s+godzin[yę]?\s*$",

        # Finsk: 3 tunnin päästä
        r"\b(\d+)\s+tunnin\s+päästä\s*$",
    )

    for pattern in relative_hour_patterns:
        match = re.search(pattern, folded)
        if match:
            hours = parse_number(match.group(1))
            place = text[:match.start()].strip(" ,")
            return place, timedelta(hours=hours)

    relative_day_patterns = (
        # Norsk bokmål/nynorsk, svensk, dansk, engelsk, tysk, nederlandsk
        rf"\b(?:om|in|over)\s+{NUMBER_PATTERN}\s+"
        r"(?:dag|dage|dager|dagar|dagen|dagene|days?|tage|tagen)\s*$",

        # Islandsk: eftir 3 daga
        r"\beftir\s+(\d+)\s+daga\s*$",

        # Polsk: za 3 dni
        r"\bza\s+(\d+)\s+dni\s*$",

        # Finsk: 3 päivän päästä / 3 päivää
        r"\b(\d+)\s+(?:päivän\s+päästä|päivää)\s*$",
    )

    for pattern in relative_day_patterns:
        match = re.search(pattern, folded)
        if match:
            days = parse_number(match.group(1))
            place = text[:match.start()].strip(" ,")
            return place, days

    weekday_names = "|".join(
        re.escape(name)
        for name in sorted(WEEKDAYS, key=len, reverse=True)
    )

    weekday_match = re.search(
        rf"(?:\b(?:på|next|am|kommende|neste|nästa|næsta|"
        rf"volgende|á|w|we|następny|następna|ensi)\s+)?"
        rf"({weekday_names})\s*$",
        folded,
    )

    if weekday_match:
        weekday = WEEKDAYS[weekday_match.group(1)]
        today = datetime.now(LOCAL_TIMEZONE).date().weekday()
        days = (weekday - today) % 7

        # En ukedag uten «i dag» betyr neste forekomst av den dagen.
        if days == 0:
            days = 7

        place = text[:weekday_match.start()].strip(" ,")
        return place, days

    return text, None


# ----------------------------------------------------------------------
# Værkommando
# ----------------------------------------------------------------------

PLACE_PREPOSITIONS = (
    "i", "på", "ved", "for", "rundt", "nær", "omkring", "utenfor",  # no/nn
    "vid", "för", "kring", "runt", "nära",                          # sv
    "í", "á", "við", "fyrir",                                       # is
    "in", "at", "on", "near", "around", "by",                       # en
    "fur", "aboot",                                                 # sco
    "im", "bei", "für", "auf", "um",                                # de
    "bij", "op", "voor", "rond",                                    # nl
    "w", "we", "na", "przy", "dla", "koło",                         # pl
    "ì",
)

PLACE_PREPOSITION_PATTERN = "|".join(
    re.escape(word)
    for word in sorted(PLACE_PREPOSITIONS, key=len, reverse=True)
)


def weather_request(command: str):
    words = command.strip().split()

    if not words:
        return False, None, None, None

    first = normalize_command_text(words[0])

    # Enkel form: ,vær Oslo i morgon / ,weather Edinburgh tomorrow
    language = lookup_command_word(first, WEATHER_WORDS)
    if language is not None:
        place_text = " ".join(words[1:]).strip()
        place_match = re.match(
            rf"^(?:{PLACE_PREPOSITION_PATTERN})\s+(.+)$",
            place_text,
            re.IGNORECASE,
        )
        if place_match:
            place_text = place_match.group(1)
        place, forecast_day = parse_forecast_day(
            place_text
        )
        return True, resolve_place_nickname(place) or None, language, forecast_day

    # Se etter et kjent værord inne i setningen.
    language = None

    for word in words:
        clean = re.sub(
            r"^[^\wæøåäöðþ]+|[^\wæøåäöðþ]+$",
            "",
            word.casefold(),
        )
        clean = normalize_command_text(clean)

        language = lookup_command_word(clean, WEATHER_WORDS)
        if language is not None:
            break

    if language is None:
        return False, None, None, None

    # For eksempel «hvordan er været i Oslo» eller
    # «what is the weather in Edinburgh».
    match = re.search(
        r"\b(?:i|in|í|ì|w|we)\s+(.+)$",
        command,
        re.IGNORECASE,
    ) or re.search(
        rf"(?<!\w)(?:{PLACE_PREPOSITION_PATTERN})\s+(.+)$",
        command,
        re.IGNORECASE,
    )

    if match:
        place, forecast_day = parse_forecast_day(
            match.group(1).strip()
        )
        return True, resolve_place_nickname(place) or None, language, forecast_day

    return True, None, language, None


# ----------------------------------------------------------------------
# Geokoding via Nominatim
# ----------------------------------------------------------------------

def geocode_place_sync(place: str):
    params = {
        "q": place,
        "format": "jsonv2",
        "limit": 1,
        "addressdetails": 1,
    }

    url = (
        "https://nominatim.openstreetmap.org/search?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )

    with urllib.request.urlopen(request, timeout=10) as response:
        result = json.load(response)

    if not result:
        return None

    item = result[0]
    address = item.get("address", {})
    country = address.get("country", "")

    display_name = (
        item.get("name")
        or address.get("village")
        or address.get("hamlet")
        or address.get("town")
        or address.get("city")
        or address.get("municipality")
        or place
    )

    lat = float(item["lat"])
    lon = float(item["lon"])

    return lat, lon, display_name, country


async def geocode_place(place: str):
    try:
        return await asyncio.to_thread(geocode_place_sync, place)

    except Exception as exc:
        logger.exception("Geokoding feilet for %r", place)
        return None


# ----------------------------------------------------------------------
# Vær via MET
# ----------------------------------------------------------------------

def fetch_weather_sync(lat: float, lon: float):
    params = {
        "lat": f"{lat:.4f}",
        "lon": f"{lon:.4f}",
    }

    url = (
        "https://api.met.no/weatherapi/locationforecast/2.0/compact?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )

    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def clean_symbol(symbol: str):
    for suffix in ("_day", "_night", "_polartwilight"):
        if symbol.endswith(suffix):
            return symbol.removesuffix(suffix)

    return symbol


def translate_symbol(symbol: str, language: str):
    symbol = clean_symbol(symbol)
    symbol = WEATHER_SYMBOL_ALIASES.get(symbol, symbol)
    translations = WEATHER_SYMBOLS.get(symbol)

    if not translations:
        return None

    return translations.get(language, translations.get("en"))


def format_weather_condition(symbol: str, language: str):
    condition = translate_symbol(symbol, language)
    if condition is None:
        return None

    clean_weather_symbol = clean_symbol(symbol)
    icon = (
        "⛈️"
        if "thunder" in clean_weather_symbol
        else WEATHER_ICONS.get(
            WEATHER_SYMBOL_ALIASES.get(
                clean_weather_symbol,
                clean_weather_symbol,
            )
        )
    )
    if icon:
        return f"{icon} {condition}"

    return condition


# Språk som brukar desimalpunktum; alle andre får desimalkomma.
DECIMAL_POINT_LANGUAGES = {"en", "sco"}


def format_number(value, language, spec="g"):
    text = format(value, spec)
    if language in DECIMAL_POINT_LANGUAGES:
        return text
    return text.replace(".", ",")


def format_coordinates(lat, lon, language, coordinate_format="dd"):
    label = COORDINATE_LABELS.get(language, COORDINATE_LABELS["en"])
    if coordinate_format == "dd_comma":
        lat_text = format_number(lat, language, ".4f")
        lon_text = format_number(lon, language, ".4f")
        # Semikolon skil verdiane når komma er desimalteikn.
        separator = "; " if "," in lat_text + lon_text else ", "
        return f"{label}: {lat_text}{separator}{lon_text}"
    if coordinate_format == "dms":
        north, south, east, west = DMS_DIRECTIONS.get(
            language,
            ("N", "S", "E", "W"),
        )

        def as_dms(value, positive_direction, negative_direction):
            total_seconds = round(abs(value) * 3600)
            degrees, remainder = divmod(total_seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            direction = (
                positive_direction if value >= 0 else negative_direction
            )
            return f"{degrees}°{minutes}′{seconds}″{direction}"

        return (
            f"{as_dms(lat, north, south)}, {as_dms(lon, east, west)}"
        )

    return f"{label}: {lat:.4f}, {lon:.4f}"


# ----------------------------------------------------------------------
# Formatering av vær
# ----------------------------------------------------------------------

def format_weather(
    place,
    language,
    temperature,
    condition,
    precipitation,
    wind,
):
    bits = [f"{format_number(temperature, language)} °C"]

    if condition:
        bits.append(condition)

    match language:
        case "nn" | "no":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm neste time")
            if wind is not None:
                bits.append(f"vind {format_number(wind, language)} m/s")

        case "sv":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm nästa timme")
            if wind is not None:
                bits.append(f"vind {format_number(wind, language)} m/s")

        case "da":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm næste time")
            if wind is not None:
                bits.append(f"vind {format_number(wind, language)} m/s")

        case "is":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm næstu klukkustund")
            if wind is not None:
                bits.append(f"vindur {format_number(wind, language)} m/s")

        case "sco":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm in the neist oor")
            if wind is not None:
                bits.append(f"wind {format_number(wind, language)} m/s")

        case "de":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm in der nächsten Stunde")
            if wind is not None:
                bits.append(f"Wind {format_number(wind, language)} m/s")

        case "nl":
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm in het komende uur")
            if wind is not None:
                bits.append(f"wind {format_number(wind, language)} m/s")

        case "pl":
            if precipitation is not None:
                bits.append(
                    f"{format_number(precipitation, language)} mm w ciągu najbliższej godziny"
                )
            if wind is not None:
                bits.append(f"wiatr {format_number(wind, language)} m/s")

        case "fi":
            if precipitation is not None:
                bits.append(
                    f"{format_number(precipitation, language)} mm seuraavan tunnin aikana"
                )
            if wind is not None:
                bits.append(f"tuuli {format_number(wind, language)} m/s")

        case _:
            if precipitation is not None:
                bits.append(f"{format_number(precipitation, language)} mm in the next hour")
            if wind is not None:
                bits.append(f"wind {format_number(wind, language)} m/s")

    return f"{place}: " + ", ".join(bits)


def local_entry_date(entry):
    timestamp = datetime.fromisoformat(
        entry["time"].replace("Z", "+00:00")
    )
    return timestamp.astimezone(LOCAL_TIMEZONE).date()


def format_daily_forecast(place, target_date, entries, language):
    if not entries:
        return None

    noon = datetime.combine(
        target_date,
        time(12, 0),
        tzinfo=LOCAL_TIMEZONE,
    )

    def local_entry_time(entry):
        return datetime.fromisoformat(
            entry["time"].replace("Z", "+00:00")
        ).astimezone(LOCAL_TIMEZONE)

    chosen = min(
        entries,
        key=lambda entry: abs(local_entry_time(entry) - noon),
    )

    data = chosen["data"]
    instant = data["instant"]["details"]
    temperature = instant.get("air_temperature")
    wind = instant.get("wind_speed")

    next_6_hours = data.get("next_6_hours", {})
    symbol = next_6_hours.get("summary", {}).get("symbol_code")
    precipitation = next_6_hours.get("details", {}).get(
        "precipitation_amount"
    )

    parts = []

    if temperature is not None:
        parts.append(f"{format_number(temperature, language)} °C")

    if symbol:
        condition = format_weather_condition(symbol, language)
        if condition:
            parts.append(condition)

    precipitation_units = {
        "nn": "mm / 6 t",
        "no": "mm / 6 t",
        "sv": "mm / 6 tim",
        "da": "mm / 6 timer",
        "is": "mm / 6 klst.",
        "en": "mm / 6 h",
        "sco": "mm / 6 oors",
        "de": "mm / 6 Std.",
        "nl": "mm / 6 uur",
        "pl": "mm / 6 godz.",
        "fi": "mm / 6 h",
    }
    wind_labels = {
        "nn": "vind",
        "no": "vind",
        "sv": "vind",
        "da": "vind",
        "is": "vindur",
        "en": "wind",
        "sco": "wind",
        "de": "Wind",
        "nl": "wind",
        "pl": "wiatr",
        "fi": "tuuli",
    }

    if precipitation is not None:
        unit = precipitation_units.get(language, precipitation_units["en"])
        parts.append(f"{format_number(precipitation, language)} {unit}")

    if wind is not None:
        label = wind_labels.get(language, wind_labels["en"])
        parts.append(f"{label} {format_number(wind, language)} m/s")

    if not parts:
        return None

    return f"{place} {target_date.strftime('%d.%m')}: " + ", ".join(parts)


async def get_weather(
    place: str,
    language: str,
    forecast_day=None,
    show_coords=True,
    coordinate_format="dd",
):
    location = await geocode_place(place)

    if location is None:
        return None

    lat, lon, display_name, country = location

    logger.info(
        f"Geokoding: {place!r} -> {display_name!r}, "
        f"{country} ({lat:.4f}, {lon:.4f})"
    )

    try:
        data = await asyncio.to_thread(fetch_weather_sync, lat, lon)
        timeseries = data["properties"]["timeseries"]

        if isinstance(forecast_day, int):
            if not 0 <= forecast_day <= 7:
                return None

            target_date = (
                datetime.now(LOCAL_TIMEZONE).date()
                + timedelta(days=forecast_day)
            )

            day_entries = [
                entry
                for entry in timeseries
                if local_entry_date(entry) == target_date
            ]

            daily = format_daily_forecast(
                display_name,
                target_date,
                day_entries,
                language,
            )

            if daily is None:
                return None

            response = f"{daily} {country}"
            if show_coords:
                coordinates = format_coordinates(
                    lat,
                    lon,
                    language,
                    coordinate_format,
                )
                response += f", {coordinates}"
            return response

        ts = timeseries[0]
        place_label = display_name

        if isinstance(forecast_day, timedelta):
            if not timedelta(0) <= forecast_day <= timedelta(days=7):
                return None

            target = datetime.now(LOCAL_TIMEZONE) + forecast_day

            def entry_time(entry):
                return datetime.fromisoformat(
                    entry["time"].replace("Z", "+00:00")
                ).astimezone(LOCAL_TIMEZONE)

            # Bare timesoppløste punkt gir «neste time»; lenger fram har
            # MET kun 6-timersverdier.
            hourly = [
                entry
                for entry in timeseries
                if "next_1_hours" in entry["data"]
            ]
            if not hourly:
                return None

            ts = min(hourly, key=lambda e: abs(entry_time(e) - target))
            if abs(entry_time(ts) - target) > timedelta(hours=1):
                return None

            when = entry_time(ts)
            if when.date() == datetime.now(LOCAL_TIMEZONE).date():
                place_label = f"{display_name} {when:%H:%M}"
            else:
                place_label = f"{display_name} {when:%d.%m %H:%M}"

        instant = ts["data"]["instant"]["details"]

        temperature = instant["air_temperature"]
        wind = instant.get("wind_speed")

        next_hour = ts["data"].get("next_1_hours", {})
        symbol = next_hour.get("summary", {}).get("symbol_code")
        precipitation = next_hour.get("details", {}).get(
            "precipitation_amount"
        )

    except Exception as exc:
        logger.exception("Værdata feilet for %r", display_name)
        return None

    condition = (
        format_weather_condition(symbol, language) if symbol else None
    )

    weather = format_weather(
        place_label,
        language,
        temperature,
        condition,
        precipitation,
        wind,
    )

    response = f"{weather} {country}"
    if show_coords:
        coordinates = format_coordinates(
            lat,
            lon,
            language,
            coordinate_format,
        )
        response += f", {coordinates}"
    return response


# ----------------------------------------------------------------------
# grefsenbot
# ----------------------------------------------------------------------

async def configure_path_hash_size(mc):
    if PATH_HASH_SIZE is None:
        return

    if PATH_HASH_SIZE not in (1, 2, 3):
        raise ValueError(
            f"PATH_HASH_SIZE må vere 1, 2 eller 3, ikkje {PATH_HASH_SIZE!r}"
        )

    # Firmware mode: 0 = 1 byte, 1 = 2 bytes, 2 = 3 bytes.
    wanted_mode = PATH_HASH_SIZE - 1
    current_mode = await mc.commands.get_path_hash_mode()

    if current_mode == wanted_mode:
        logger.info("Path-hash-storleik er %d byte", PATH_HASH_SIZE)
        return

    result = await mc.commands.set_path_hash_mode(wanted_mode)

    if result.type == EventType.ERROR:
        raise RuntimeError(
            f"Kunne ikke setje path-hash-storleik til "
            f"{PATH_HASH_SIZE} byte: {result.payload}"
        )

    logger.info(
        "Path-hash-storleik endra frå %d til %d byte",
        current_mode + 1,
        PATH_HASH_SIZE,
    )


async def configure_name(mc):
    if not ADVERT_NAME:
        return

    result = await mc.commands.set_name(ADVERT_NAME)

    if result.type == EventType.ERROR:
        raise RuntimeError(
            f"Kunne ikke setje nodenamn til {ADVERT_NAME!r}: {result.payload}"
        )

    logger.info("Nodenamn er %r", ADVERT_NAME)


async def send_advert(mc):
    result = await mc.commands.send_advert(flood=ADVERT_FLOOD)

    if result.type == EventType.ERROR:
        logger.error("Advert feila: %r", result.payload)
    else:
        logger.info("Sende %s", "flood-advert" if ADVERT_FLOOD else "lokal advert")


async def periodic_adverts(mc, interval_hours):
    while True:
        await asyncio.sleep(interval_hours * 3600)
        try:
            await send_advert(mc)
        except Exception:
            logger.exception("Periodisk advert feila")


async def main(args):
    logger.info("Kobler til openHop på [%s]:%s ...", HOST, PORT)

    try:
        mc = await MeshCore.create_tcp(HOST, PORT)
        logger.info("Tilkoblet")
    except Exception as e:
        logger.exception(f"Kunne ikke koble til openHop: {e}")
        return

    await configure_path_hash_size(mc)
    await configure_name(mc)

    for name in (ADVERT_NAME, (mc.self_info or {}).get("name")):
        if name:
            BOT_NAMES.add(name.strip())
    logger.info("Svarar på namna %s", ", ".join(sorted(BOT_NAMES)))

    # Public på slot 0 røres ikke.
    # Hashtag-kanalene konfigureres eksplisitt.
    for channel_idx, channel_name in CHANNELS.items():
        if not channel_name.startswith("#"):
            continue

        result = await mc.commands.set_channel(
            channel_idx,
            channel_name,
            hashtag_secret(channel_name),
        )

        if result.type == EventType.ERROR:
            raise RuntimeError(
                f"Kunne ikke konfigurere "
                f"{channel_name}: {result.payload}"
            )

    logger.info(
        "Lytter diskré på "
        + ", ".join(CHANNELS.values())
        + "."
    )

    async def reply(channel_idx: int, text: str):
        result = await mc.commands.send_chan_msg(
            channel_idx,
            text,
        )

        if result.type == EventType.ERROR:
            logger.error(
                "TX-feil på %s: %r",
                CHANNELS[channel_idx],
                result.payload,
            )
        else:
            logger.debug("TX %s: %s", CHANNELS[channel_idx], text)
            chat_log(CHANNELS[channel_idx], True, "TX grefsenbot: %s", text)
            channel_history[channel_idx].append(
                {
                    "sender": "grefsenbot",
                    "text": text,
                }
            )

    async def on_channel_message(event):
        payload = event.payload

        if not isinstance(payload, dict):
            return

        channel_idx = payload.get("channel_idx")

        if channel_idx not in CHANNELS:
            return

        text = payload.get("text")

        if not text or ": " not in text:
            return

        sender, message = text.split(": ", 1)

        chat_log(CHANNELS[channel_idx], True, "RX %s: %s", sender, message)

        channel_history[channel_idx].append(
            {
                "sender": sender,
                "text": message,
            }
        )

        command = parse_command(message)

        if command is None:
            return

        logger.info(
            f"RX {CHANNELS[channel_idx]} "
            f"{sender!r}: {command!r}"
        )

        await handle_command(
            command,
            sender,
            lambda text: reply(channel_idx, text),
            CHANNELS[channel_idx],
        )

    async def handle_command(command, sender, respond, where):
        # Spark / kick
        is_kick, target, kick_language = kick_request(command)

        if is_kick:
            if target is None:
                await respond(
                    KICK_MISSING.get(kick_language, KICK_MISSING["en"])
                )
                return

            template = KICK_REPLIES.get(
                kick_language,
                KICK_REPLIES["en"],
            )

            await respond(template.format(target=target))
            return

        # Kjeldekode
        is_source, source_language = source_request(command)

        if is_source:
            await respond(
                SOURCE_REPLIES.get(source_language, SOURCE_REPLIES["en"])
            )
            return

        # Vær
        is_weather, place, language, forecast_day = weather_request(
            command
        )

        if is_weather:
            if place is None:
                await respond(NO_LOCATION.get(language, NO_LOCATION["en"]))
                return

            forecast = await get_weather(
                place,
                language,
                forecast_day,
                args.show_coords,
                args.coordinate_format,
            )

            logger.info(
                "Værforespørsel frå %s i %s: stad=%r, dag=%r, svar=%r",
                sender,
                where,
                place,
                forecast_day,
                forecast,
            )

            if forecast:
                quip = place_quip(place)

                if quip:
                    forecast = f"{forecast} {quip}"

                await respond(forecast)

            return

        # Andre kommandoer
        if command.casefold().strip() == "halló":
            await respond(f"Halló {sender}!")
            return

        cmd = normalize_command_text(command.strip())

        match cmd:
            case "teisen" | "theisen":
                await respond("https://www.youtube.com/watch?v=cFP86wAvp-8")

            case "ping":
                await respond("pong")

            case "test":
                await respond("123")

            case "pang":
                await respond("🔫💥")

            case "jalla":
                await respond("JALLA! JALLA! https://www.imdb.com/title/tt0269389/")

            # Norsk
            case "hei" | "heisann" | "hallo":
                await respond(f"Hei {sender}!")

            # Svensk
            case "hej" | "halla":
                await respond(f"Hej {sender}!")

            # Dansk
            case "dav" | "goddag":
                await respond(f"Dav {sender}!")

            # Islandsk
            case "hae":
                await respond(f"Halló {sender}!")

            # Engelsk
            case "hello" | "hi":
                await respond(f"Hello {sender}!")

            # Scots
            case "hullo":
                await respond(f"Hullo {sender}! Aye.")

            # Tysk
            case "moin" | "guten tag":
                await respond(f"Moin {sender}!")

            # Nederlandsk
            case "hoi" | "goedendag":
                await respond(f"Hoi {sender}!")

            # Polsk
            case "cześć" | "czesc" | "hejka":
                await respond(f"Cześć {sender}!")

            # Finsk
            case "moi" | "terve":
                await respond(f"Moi {sender}!")

            case _ if lookup_command_word(cmd, HELP_WORDS) is not None:
                messages = help_messages(
                    lookup_command_word(cmd, HELP_WORDS)
                )
                for help_message in messages:
                    await respond(help_message)

            # Ukjent kommando: vær stille.
            case _:
                return

    mc.subscribe(
        EventType.CHANNEL_MSG_RECV,
        on_channel_message,
    )

    def contact_label(contact, fallback):
        name = (contact or {}).get("adv_name")
        return f"{name} [{fallback}]" if name else f"[{fallback}]"

    def dm_log_name(contact, prefix):
        return (contact or {}).get("adv_name") or prefix

    async def send_direct(contact, prefix: str, text: str):
        result = await mc.commands.send_msg(contact, text)
        label = contact_label(contact, prefix)

        if result.type == EventType.ERROR:
            logger.error("DM-TX-feil til %s: %r", label, result.payload)
        else:
            logger.info("DM-TX %s: %s", label, text)
            chat_log(dm_log_name(contact, prefix), False, "TX grefsenbot: %s", text)

    async def on_direct_message(event):
        payload = event.payload

        if not isinstance(payload, dict):
            return

        prefix = payload.get("pubkey_prefix") or ""
        text = payload.get("text") or ""
        contact = (
            mc.get_contact_by_key_prefix(prefix)
            or find_contact_by_prefix(prefix)
        )
        label = contact_label(contact, prefix)

        chat_log(dm_log_name(contact, prefix), False, "RX %s: %s", label, text)

        # Signed and CLI messages are not chat; don't answer them.
        if payload.get("txt_type", 0) != 0 or contact is None:
            if contact is None:
                logger.warning("DM frå ukjend avsendar %s", prefix)
            return

        # The comma prefix is optional in DMs.
        command = parse_command(text) or text.strip()
        if not command:
            return

        sender = contact.get("adv_name") or prefix
        logger.info("DM-RX %r: %r", label, command)

        replied = False

        async def respond(reply_text):
            nonlocal replied
            replied = True
            await send_direct(contact, prefix, reply_text)

        await handle_command(command, sender, respond, f"DM {label}")

        # Unknown commands are ignored in channels, but silence in a DM
        # just looks like the bot is down.
        if not replied:
            logger.info("Ukjend DM-kommando frå %r: %r", label, command)
            await respond(random.choice(DM_CLUELESS_REPLIES))

    mc.subscribe(
        EventType.CONTACT_MSG_RECV,
        on_direct_message,
    )

    async def sync_contacts():
        await mc.ensure_contacts(follow=True)
        changed = False
        for contact in mc.contacts.values():
            changed |= remember_contact(contact)
        if changed:
            save_contacts()

    async def on_new_contact(event):
        # Only pushed when the radio does not auto-add contacts.
        if remember_contact(event.payload):
            save_contacts()

    async def on_contact_change(event):
        try:
            await sync_contacts()
        except Exception:
            logger.exception("Kunne ikkje oppdatere kontaktlista")

    load_contacts()
    await sync_contacts()
    logger.info("Kontaktlista har %d kontaktar", len(contacts))

    mc.subscribe(EventType.NEW_CONTACT, on_new_contact)
    mc.subscribe(EventType.ADVERTISEMENT, on_contact_change)
    mc.subscribe(EventType.PATH_UPDATE, on_contact_change)

    await mc.start_auto_message_fetching()

    if ADVERT_ON_STARTUP:
        await send_advert(mc)

    advert_task = None
    if ADVERT_INTERVAL_HOURS:
        if ADVERT_INTERVAL_HOURS < 0:
            raise ValueError(
                "ADVERT_INTERVAL_HOURS kan ikkje vere negativ, ikkje "
                f"{ADVERT_INTERVAL_HOURS!r}"
            )
        advert_task = asyncio.create_task(
            periodic_adverts(mc, ADVERT_INTERVAL_HOURS)
        )
        logger.info("Sender advert kvar %s. time", ADVERT_INTERVAL_HOURS)

    try:
        while True:
            await asyncio.sleep(3600)

    finally:
        if advert_task is not None:
            advert_task.cancel()
        await mc.disconnect()


if __name__ == "__main__":
    args = configure_logging()
    load_config(args.config)
    try:
        asyncio.run(main(args))

    except KeyboardInterrupt:
        logger.info("Stoppa med Ctrl-C")

