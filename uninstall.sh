#!/bin/bash
# uninstall.sh
# Uninstallation script for KDE Connect SMS TUI

echo "KDE Connect SMS TUI Uninstaller"
echo "================================"
echo

read -p "This will remove KDE Connect TUI. Continue? (y/n) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
  exit 0
fi

# Remove installation directory
echo "Removing installation files..."
rm -rf "$HOME/.local/share/kdeconnect-tui"

# Remove launcher
echo "Removing launcher..."
rm -f "$HOME/.local/bin/kdeconnect-tui"

# Remove desktop file
echo "Removing desktop entry..."
rm -f "$HOME/.local/share/applications/kdeconnect-tui.desktop"

# Ask about config files
read -p "Remove configuration files? (y/n) " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
  rm -rf "$HOME/.config/kdeconnect-tui"
  echo "Configuration files removed"
else
  echo "Configuration files kept at: $HOME/.config/kdeconnect-tui"
fi

echo
echo "Uninstallation complete!"
