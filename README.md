# README for GrefsenBot

## Konfigfil

Kopier grefsenbot_config.py.template til grefsenbot_config.py på ett av disse
stedene. Skriptet leter i denne rekkefølgen og bruker den første fila det finner:

1. Samme katalog som grefsenbot.py
2. `~/.config/grefsenbot/`
3. `/usr/local/etc/`
4. `/etc/`

Alternativt kan du starte skriptet med `-c`/`--config /sti/til/konfigfil.py`.
Fila skal inneholde noe sånt

```python
#!/usr/bin/env python3

from zoneinfo import ZoneInfo

HOST_IDENTIFIER = "somebot.example.com"
USER_AGENT = "GrefsenBot/0.6 somebot.example.com"
#OPENAI_API_KEY = "din-openai-nøkkel"               # Ikke i bruk (ennå?)
GROQ_API_KEY = "gsk_din_faktiske_nøkkel"            # Ikke i bruk (ennå?)

HOST = "::1"                                        # eller 127.0.0.1 hvis du ikke har fått med deg IPv6
PORT = 5234                                         # ellerno
LOCAL_TIMEZONE = ZoneInfo("Europe/Oslo")
PATH_HASH_SIZE = 2                                  # 1, 2 eller 3 byte; utelat for å la radioen bestemme

ADVERT_NAME = "somebot"                             # Navn i kontaktlista; None lar radioen bestemme
ADVERT_ON_STARTUP = True                            # Send advert ved oppstart
ADVERT_FLOOD = True                                 # Flood gjennom meshen; False når bare nærmeste naboer
ADVERT_INTERVAL_HOURS = 12                          # Timer mellom adverts; None eller 0 slår av

LOG_DIR = "~/.local/state/grefsenbot"               # Katalog for loggfiler; None slår av all fillogging
LOG_LEVEL = "INFO"                                  # Nivå for systemloggen: DEBUG, INFO, WARNING, ERROR
LOG_SYSTEM = True                                   # system.log
LOG_CHANNELS = True                                 # chat/#kanal.log
LOG_DIRECT = True                                   # chat/<navn>.log

CONTACTS_FILE = "~/.local/state/grefsenbot/contacts.json"  # Botens kontaktliste; None slår av

CHANNELS = [
    "Public",
    "#noe",
    "#rart",
    "#bla",
]
```

Lag et python virtual environment:

```sh
python3 -m venv .venv
source .venv/bin/activate
```

Installér nødvendige biblioteker

```sh
pip install --upgrade pip
pip install -r requirements.txt
```

## Kanaler

`CHANNELS` er ei enkel liste med kanalnavn. `"Public"` bruker alltid plass 0
i radioen og endres ikke. Hashtag-kanalene får plass 1, 2, 3 … i den
rekkefølgen de står i lista, og settes opp på nytt hver gang boten starter.
Rekkefølgen har altså ingen betydning utover hvilken plass i radioen de havner
på. Utelater du `"Public"`, lytter ikke boten der. Den gamle formen
`{0: "Public", 1: "#bot"}` virker fortsatt.

## Adverts

For at boten skal dukke opp i kontaktlista til andre, må den sende adverts.
Med standardoppsettet setter boten nodenavnet til `ADVERT_NAME`, sender en
flood-advert ved oppstart og deretter hver 12. time. Alle `ADVERT_*`-innstillingene
er valgfrie; utelates de, brukes standardverdiene over (uten å endre navnet).
Ikke sett intervallet for lavt – flood-adverts belaster hele meshen.

## Kontaktliste og direktemeldinger

Boten fører sin egen kontaktliste i `CONTACTS_FILE` (JSON). Den fylles med
kontaktene radioen kjenner og oppdateres hver gang det kommer inn en advert.
Lista har ingen størrelsesgrense og beholdes mellom omstarter.

Boten svarer på direktemeldinger med de samme kommandoene som i kanalene.
Komma foran kommandoen er valgfritt i direktemeldinger, så både `ping` og
`,ping` virker. I kanalene er boten stille ved ukjente kommandoer, men i
direktemeldinger svarer den at den ikke aner hva du snakker om, på et
tilfeldig språk.

## Kommandoer via navn

I stedet for komma kan du starte meldingen med botens navn, for eksempel
`@grefsenbot vær oslo i morra`. Både `@navn`, `@[navn]` (slik MeshCore-appen
lager omtaler) og bare `navn` virker, med eller uten `:` eller `,` etter.
Boten kjenner seg igjen som `grefsenbot`, `ADVERT_NAME` og navnet radioen
melder.

## Logging

I tillegg til syslog (og terminal med `-v`) kan boten logge til filer i
`LOG_DIR`:

- `system.log` – systemlogg, med nivå fra `LOG_LEVEL` (`LOG_SYSTEM`)
- `chat/#kanal.log` – én fil per kanal med all trafikk inn og ut, f.eks.
  `chat/#bot.log` og `chat/public.log` (`LOG_CHANNELS`)
- `chat/<navn>.log` – én fil per direktemeldingspartner, f.eks.
  `chat/la8pv.log` (`LOG_DIRECT`). Ukjente avsendere logges med
  starten av den offentlige nøkkelen som navn.

Filnavnene skrives med små bokstaver, og tegn som ikke passer i filnavn
byttes ut med `_`.

Sett `LOG_DIR = None` for å slå av all fillogging. Filene åpnes på nytt
automatisk når logrotate flytter dem.

## Koordinater i værmeldinger

Koordinater vises som standard i desimalgrader (`--dd`). Bruk `--dms` for
grader, minutter og sekunder uten etikett, eller `--no-coords` for å skjule
dem. Retningsbokstavene i DMS følger språkinnstillingen, for eksempel `Ø` på
norsk. `--coords` slår koordinatene på igjen.

Temperatur, nedbør og vind vises med desimalkomma, unntatt på engelsk og
skotsk, som bruker punktum. Koordinatene bruker punktum som standard, slik at
klikk-til-kart fungerer i MeshCore-klienten. `--dd-with-comma` gir
desimalkomma også i koordinatene, med semikolon mellom verdiene.

```sh
python3 grefsenbot.py --dms
```

Snurr film!
