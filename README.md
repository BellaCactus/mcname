<div align="center">

# ♡ mc name search (gui)

minecraft java username checker + “name hunting” ui.  
**desktop-only** (tkinter), **no backend**, just **python** + **mojang api**.

**dark** by default, with **accent-tinted panels** + optional **gif background**.

![Python](https://img.shields.io/badge/python-3.10%2B-0b0b0b?style=for-the-badge)
![Tkinter](https://img.shields.io/badge/ui-tkinter-ff78c8?style=for-the-badge)
![Mojang API](https://img.shields.io/badge/api-mojang-400040?style=for-the-badge)
![PyInstaller](https://img.shields.io/badge/build-pyinstaller-ff4db8?style=for-the-badge)

</div>

---

## what is this?

**mc name search** is a little desktop tool to spam-check minecraft java usernames fast, then filter the results so you can actually *see* the good ones.

it’s meant for:
- finding short names
- finding “bella + something” style names
- quick availability checks without opening 90 browser tabs
- vibe customisation (accent + background gif + icon)

---

## features

- **2 scan modes**
  - **prefix closest**: `bella` + nice suffixes (and some brute force)
  - **1-edit fuzzy**: insert / delete / replace 1 character away
- **fast-ish checking**
  - multi-threaded queue
  - retries/backoff for rate limits + flaky net
- **filters / qol**
  - show: available / taken / unknown
  - length range
  - contains / starts-with / ends-with
  - regex allow-list
  - table search box
- **customisation**
  - accent color
  - background image (supports gifs, animated if pillow is installed)
  - dim slider buttons (make bg actually visible)
  - window icon picker (best: `.ico`)

---

## repo layout

```txt
/
├─ mc_name_tool_gui.py         # the app
├─ mc_name_tool_gui.spec       # pyinstaller build recipe
├─ requirements.txt
├─ settings.default.json       # safe defaults (copy to settings.json)
├─ assets/                     # gifs / images / icon
└─ .github/workflows/          # (optional) build workflow
```

---

## setup

### run it (windows)

```powershell
py -m pip install -r requirements.txt
py mc_name_tool_gui.py
```

first run will create a `settings.json`.  
if you want a preset, copy:

```powershell
copy .\settings.default.json .\settings.json
```

---

## build an exe (pyinstaller)

```powershell
py -m pip install pyinstaller -r requirements.txt
py -m PyInstaller --clean --onefile --windowed --icon .\assets\tamers12345-mlp.ico mc_name_tool_gui.py
```

output:
- `dist\mc_name_tool_gui.exe`

---

## api notes

this uses the mojang profile endpoint:

`https://api.mojang.com/users/profiles/minecraft/<name>`

status meanings:
- **200**: taken
- **404 / 204**: usually available
- **429 / other / timeout**: unknown (rate limit / network / weirdness)

---

## gotchas

- **windows defender** sometimes quarantines pyinstaller exes.  
  if your exe “vanishes”: windows security → protection history → restore.
- animated gifs need **pillow** (already in requirements).
- `settings.json` is ignored because it contains your local paths.

---

## status

this is a living tool.  
it will keep getting more buttons. that is the curse. (:3)
