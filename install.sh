#!/bin/bash
# install.sh
# Installation script for KDE Connect SMS TUI

set -e

echo "KDE Connect SMS TUI Installer"
echo "=============================="
echo

# Check for Python 3
if ! command -v python3 &>/dev/null; then
  echo "Error: Python 3 is not installed"
  echo "Please install Python 3.8 or higher"
  exit 1
fi

# Check Python version
PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
echo "Found Python $PYTHON_VERSION"

# Check for KDE Connect
if ! command -v kdeconnect-cli &>/dev/null; then
  echo "Warning: kdeconnect-cli not found!"
  echo
  echo "Please install KDE Connect:"
  echo "  Ubuntu/Debian: sudo apt install kdeconnect"
  echo "  Arch Linux:    sudo pacman -S kdeconnect"
  echo "  Fedora:        sudo dnf install kde-connect"
  echo "  openSUSE:      sudo zypper install kdeconnect-kde"
  echo
  read -p "Continue anyway? (y/n) " -n 1 -r
  echo
  if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    exit 1
  fi
fi

# Create installation directory
INSTALL_DIR="$HOME/.local/share/kdeconnect-tui"
mkdir -p "$INSTALL_DIR"

# Determine which version to install
echo
echo "Which version would you like to install?"
echo "1) Full version with Textual (modern UI, requires pip install)"
echo "2) Enhanced with D-Bus support (real-time messages)"
echo "3) Lightweight curses version (no dependencies)"
echo
read -p "Enter choice (1-3): " CHOICE

case $CHOICE in
1)
  VERSION="textual"
  FILE="kdeconnect_sms_tui.py"
  echo "Installing Textual version..."

  # Install Python dependencies
  echo "Installing Python dependencies..."
  pipx install textual rich --include-deps
  ;;

2)
  VERSION="dbus"
  FILE="kdeconnect_sms_dbus.py"
  echo "Installing D-Bus enhanced version..."

  # Install Python dependencies
  echo "Installing Python dependencies..."
  pipx install textual rich --include-deps

  # Check for D-Bus Python
  if ! python3 -c "import dbus" 2>/dev/null; then
    echo "Warning: python-dbus not installed"
    echo "Install with: sudo apt install python3-dbus (Ubuntu/Debian)"
  fi
  ;;

3)
  VERSION="curses"
  FILE="kdeconnect_sms_curses.py"
  echo "Installing lightweight curses version..."
  echo "No additional dependencies needed!"
  ;;

*)
  echo "Invalid choice"
  exit 1
  ;;
esac

# Copy the appropriate Python file
echo
echo "Please copy the $FILE from the artifacts to:"
echo "$INSTALL_DIR/$FILE"
echo
read -p "Press Enter when done..."

# Make it executable
chmod +x "$INSTALL_DIR/$FILE"

# Create launcher script
LAUNCHER="$HOME/.local/bin/kdeconnect-tui"
mkdir -p "$HOME/.local/bin"

cat >"$LAUNCHER" <<EOF
#!/bin/bash
# KDE Connect SMS TUI Launcher

# Check for KDE Connect daemon
if ! pgrep -x "kdeconnectd" > /dev/null; then
    echo "Starting KDE Connect daemon..."
    kdeconnectd &
    sleep 2
fi

# Launch the TUI
python3 "$INSTALL_DIR/$FILE"
EOF

chmod +x "$LAUNCHER"

# Create desktop file (optional)
DESKTOP_FILE="$HOME/.local/share/applications/kdeconnect-tui.desktop"
cat >"$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=KDE Connect SMS TUI
Comment=Terminal interface for KDE Connect SMS
Icon=kdeconnect
Exec=$LAUNCHER
Terminal=true
Categories=Network;Communication;
Keywords=sms;text;message;phone;android;
EOF

# Create config directory
CONFIG_DIR="$HOME/.config/kdeconnect-tui"
mkdir -p "$CONFIG_DIR"

# Create sample contacts file
if [ ! -f "$CONFIG_DIR/contacts.json" ]; then
  cat >"$CONFIG_DIR/contacts.json" <<EOF
{
  "contacts": [
    {"name": "Example Contact", "number": "+1234567890"}
  ]
}
EOF
fi

echo
echo "Installation complete!"
echo "=============================="
echo
echo "Installation directory: $INSTALL_DIR"
echo "Configuration directory: $CONFIG_DIR"
echo "Launcher script: $LAUNCHER"
echo
echo "To run the application:"
echo "  kdeconnect-tui"
echo
echo "Or run directly:"
echo "  python3 $INSTALL_DIR/$FILE"
echo
echo "Make sure to:"
echo "1. Pair your Android device with KDE Connect"
echo "2. Enable SMS permissions in the Android app"
echo "3. Ensure both devices are on the same network"
echo
echo "For contacts, edit: $CONFIG_DIR/contacts.json"
