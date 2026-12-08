# README for GrefsenBot

## Konfigfil

Kopier grefsenbot_config.py.template til grefsenbot_config.py i samme katalog som
skriptet, eller start skriptet med `-c`/`--config /sti/til/konfigfil.py`. Fila
skal inneholde noe sånt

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

Snurr film!
