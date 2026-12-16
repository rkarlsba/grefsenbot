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

CHANNELS = {
    0: "Public",
    1: "#noe",
    2: "#rart",
    3: "#bla",
}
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
