# Dynamic Pill — Standalone Optical Glass HUD (Linux & Windows)

A standalone 60 FPS desktop island HUD for **Linux** (`GTK4` + `OpenGL ES 3.2` + `XWayland RGBA`) and **Windows 10/11** (`PySide6` + `Win32` + wallpaper-synced optical blur) with **zero screen-recording indicator** and **zero focus stealing**.

> Built by **ganidotcom** with the help of AI.

## Screenshots

<p align="center">
  <img src="docs/screenshots/compact-glow.png" alt="Compact floating pill with orbiting hover glow and live net speed" width="520" />
</p>

| Style Studio (14 Themes & Optical Glass) | Built-In Glass Mini-Games (`Breaker` / `Flappy` / `Snake`) |
| :---: | :---: |
| <img src="docs/screenshots/style-studio.png" alt="Style Studio with 14 themes, opacity, blur, glow, and dock controls" width="420" /> | <img src="docs/screenshots/mini-games.png" alt="Mouse-native Breaker mini-game inside the pill" width="420" /> |

### All 14 Built-In Themes

<p align="center">
  <img src="docs/screenshots/themes-gallery.png" alt="All 14 Dynamic Pill themes: 7 Neutral & Dark Studio Glass and 7 Colour Gradients" width="840" />
</p>

## Features

- **Real Optical Glassmorphism (`#version 300 es`)**:
  - Live GNOME wallpaper monitoring (`.jxl`, `.png`, `.jpg`, `.webp`) mapped to exact `(x, y)` screen coordinates with 2-tier 17-tap Gaussian blur FBO pyramid, curved SDF bevel refraction, RGB chromatic dispersion, and frosted blur toggle (`Blur: On/Off`).
  - Smooth Gemini-style orbiting hover comet glow (toggleable) + diagonal colour gradient overlay (toggleable).
  - Dynamic click-through input region (`XShape`) and non-focus-stealing EWMH `DOCK` hints.
- **Morphing Pill & Fluid Docking**:
  - Live **Net Speed** (default), optional Clock, Battery, Media EQ, and Connectivity dots — all customizable.
  - Auto **Horizontal / Vertical** orientation when dragged to left/right screen edges with inward on-screen expansion.
  - Elastic magnetic pull and critically-damped spring-glide auto-docking to top center.
  - Scroll on pill for Volume (`Shift+Scroll` for Brightness), middle-click for Play/Pause, drag to reposition, double-click grip to reset.
- **Media (`MPRIS2` + Local `~/Music` Playlist + 24-Band FFT)**:
  - Controls any MPRIS player plus a built-in GStreamer local playlist scanning `~/Music` directly inside the pill.
  - Real-time 24-band PipeWire/GStreamer FFT spectrum visualizer and album-art palette aura.
- **Live Hardware OSD & Quick Controls**:
  - Auto-expanding HUD for Volume, Mic, Screen Brightness, and AC/Battery state.
  - Volume/Brightness sliders, Wi-Fi (`nmcli`), Bluetooth (`BlueZ`), Mic toggles, PipeWire Output/Input switcher, circular CPU/RAM/Battery gauges, and 1-click **Clear RAM (cache)** & **Clear Storage (temp/safe)** actions.
- **Focus & Persistent Drop Shelf**:
  - Pomodoro (`25m / 5m / 15m`), Custom Timer, Stopwatch, and drag-in/drag-out file Drop Shelf.
- **3 Built-In Glass Mini-Games**:
  - Mouse-native **Breaker**, **Flappy**, and **Snake** (playable without stealing keyboard focus) with persisted high scores.
- **14 Themes & Style Studio**:
  - 7 Neutral/Dark (`liquid`, `void`, `obsidian`, `carbon`, `graphite`, `slate`, `midnight`) + 7 Colour Gradients (`aurora`, `cyber`, `sunset`, `sakura`, `emerald`, `solar`, `prism`), plus Opacity, Refraction, Pill Size, and Hover/Click-to-Expand controls.

## Requirements

Works out of the box on **GNOME** (Wayland via XWayland, or X11) across Debian, Ubuntu, Fedora, and Arch. On other desktop environments (KDE, XFCE, Cinnamon), all core features work while wallpaper-synced blur and GNOME brightness DBus fall back gracefully.

- **Debian / Ubuntu**:
  ```bash
  sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-pipewire \
    python3-opengl python3-pil wireplumber network-manager
  ```
- **Fedora**:
  ```bash
  sudo dnf install python3-gobject gtk4 gstreamer1-plugins-good gstreamer1-plugins-bad-free \
    pipewire-gstreamer python3-pyopengl python3-pillow wireplumber NetworkManager
  ```
- **Arch Linux**:
  ```bash
  sudo pacman -S python-gobject gtk4 gst-plugins-good gst-plugins-bad gst-plugin-pipewire \
    python-opengl python-pillow wireplumber networkmanager
  ```

## Install & Usage

### Windows 10 / 11 (Standalone `.exe` or Source)
- **Direct Download**: Grab `DynamicPill-windows-x64.exe` from the [Releases](https://github.com/ganidotcom/dynamic-pill/releases) page and double-click to run (includes System Tray icon and a `Startup` toggle in the `Style` tab).
- **Run from Source**:
  ```powershell
  pip install -r windows\requirements.txt
  python windows\main_win.py
  ```
- **Build Local `.exe`**: Run `windows\build_exe.bat` (outputs `dist\DynamicPill-windows-x64.exe`).

### Linux (`.deb`, `.tar.gz`, or Source)
```bash
./install.sh
dynamic-pill --toggle
dynamic-pill --tab media|controls|focus|games|style
dynamic-pill --theme aurora
dynamic-pill --osd-demo
dynamic-pill --reset-pos
dynamic-pill --quit
```

Run `./uninstall.sh` to stop the `systemd --user` service and remove symlinks.

## Tests

```bash
systemctl --user stop dynamic-pill.service && sleep 1
python3 -m unittest discover -s tests -v
systemctl --user start dynamic-pill.service
```
