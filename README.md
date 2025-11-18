# KDE SMS TUI

A terminal user interface (TUI) for SMS messaging built with Python and Textual, integrated with KDE Connect via D-Bus for real SMS functionality.

## Features

- ✅ **KDE Connect Integration**: Access real SMS messages from your Android phone via D-Bus
- ✅ **Message Pagination**: Loads only 20 messages at a time, scroll up for more history
- ✅ **Conversation Inbox**: View your 50 most recent conversations
- ✅ **Send & Receive**: Real-time SMS messaging through KDE Connect
- ✅ **File Attachments**: Send images, videos, and files via yazi file picker
- ✅ **Contact Resolution**: Automatically resolves phone numbers to contact names
- ✅ **Vim-style Navigation**: Familiar keybinds for efficient navigation
- ✅ **Tmux Integration**: Popup file picker when running in tmux
- ✅ **Smart Message Labeling**: Clearly shows sent vs received messages

## Prerequisites

- **KDE Connect**: Must be installed and running
  - Ubuntu/Debian: `sudo apt install kdeconnect`
  - Arch Linux: `sudo pacman -S kdeconnect`
  - Fedora: `sudo dnf install kde-connect`
- **Android App**: Install KDE Connect from Google Play Store
- **Device Pairing**: Pair your phone with your computer using KDE Connect
- **SMS Permissions**: Enable SMS permissions in the KDE Connect Android app

## Installation

### System Dependencies

```bash
# Install D-Bus development libraries (required for dbus-python)
# Ubuntu/Debian:
sudo apt install python3-dbus libdbus-1-dev libgirepository1.0-dev

# Arch Linux:
sudo pacman -S python-dbus python-gobject

# Fedora:
sudo dnf install python3-dbus dbus-devel gobject-introspection-devel
```

### Python Dependencies

```bash
pip install -r requirements.txt
```

## Usage

Run the application:

```bash
python main.py
```

## Keyboard Shortcuts

### Global Commands
- **Ctrl+Q** - Quit application
- **Ctrl+R** - Refresh inbox and current conversation
- **Ctrl+L** - Refresh just the current conversation (preserves scroll position)
- **Ctrl+A** - Attach file (opens yazi file picker)
- **n** - New message (focus recipient input)

### Navigation
- **m** - Focus on message view (enables scrolling through conversation)
- **i** - Focus on message input field
- **g** - Jump to top (works for both inbox and message view based on focus)
- **G** - Jump to bottom (context-sensitive like `g`)
- **Tab** - Cycle through widgets

### Message Input
- **Enter** - Send message
- **Shift+Enter** - New line in message (for multi-line messages)

### Yazi File Picker (when open via Ctrl+A)
- **o** or **s** - Select file and attach
- **q** - Cancel without selecting
- Navigate with arrow keys or vim keys (hjkl)

## Quick Start Guide

1. **Select a conversation**: Navigate inbox with arrow keys or click a contact
2. **Type your message**: Start typing (auto-focuses input) or press `i`
3. **Send**: Press Enter
4. **Attach files**: Press Ctrl+A, select file with `o` or `s`
5. **Scroll through history**: Press `m` to focus messages, then use arrow keys
   - Scroll to top to automatically load 20 more older messages
6. **Jump around**: Use `g`/`G` to jump to top/bottom of either inbox or messages

## How It Works

This application connects to KDE Connect via D-Bus to access SMS messages from your paired Android device. All messages are fetched directly from your phone - nothing is stored locally. The app automatically:

1. Discovers paired KDE Connect devices on your system
2. Connects to the first device with SMS capability
3. Fetches conversation lists and messages via D-Bus
4. Listens for incoming message notifications in real-time
5. Sends messages through KDE Connect to your phone

## Troubleshooting

**"KDE Connect not connected" error:**
- Ensure KDE Connect daemon is running: `kdeconnectd &`
- Check your phone is paired: `kdeconnect-cli -l`
- Verify SMS plugin is enabled in the Android app
- Make sure both devices are on the same network

**No conversations showing:**
- Ensure you have SMS conversations on your phone
- Grant SMS permissions in KDE Connect Android app
- Try refreshing: restart the TUI application

**Messages not sending:**
- Check device connection: `kdeconnect-cli -l`
- Verify the phone number format (include country code if needed)
- Check KDE Connect logs: `journalctl -f | grep kdeconnect`

## File Attachments Setup

To use file attachments, you need to configure yazi:

1. Add this to `~/.config/yazi/keymap.toml`:

```toml
[[manager.prepend_keymap]]
on = [ "o", "s" ]
run = "close --submit"
desc = "Select file and exit (for chooser mode)"
```

2. Usage:
   - Press **Ctrl+A** or click 📎 button
   - Navigate in yazi to your file
   - Press **o** or **s** to select (not Enter!)
   - File appears in yellow above message input
   - Send message - attachment goes with it

### Tmux Popup (Recommended)

Run the app in tmux for a better file picking experience:

```bash
tmux new -s sms
python main.py
```

The yazi file picker will appear as a 90% popup overlay instead of taking over the whole terminal.

## Logging

Debug logs are written to `/tmp/kdesms-tui.log`. Useful for troubleshooting:

```bash
tail -f /tmp/kdesms-tui.log
```

## Architecture Notes

### Message Structure

KDE Connect D-Bus conversation data:
```
[0] = eventField (int32)
[1] = body (string)
[2] = addresses (list)
[3] = timestamp (int64) in milliseconds
[4] = type (int32) - 1=inbox/received, 2=sent
[5] = read (int32)
[6] = threadID (int64)
[7] = uID (int32) - unique message ID
[8] = subID (int64)
[9] = attachments (list)
```

### State Management

- **Message Caching**: Messages cached in memory by thread ID
- **Duplicate Detection**: Uses uID (field [7]) for reliable deduplication
- **Pagination**: Tracks loaded message ranges per conversation
- **Real-time Updates**: Only messages <5 seconds old trigger UI updates (prevents lag)

## Known Issues & Notes

### Attachments
- **Status**: D-Bus call succeeds (check logs: `/tmp/kdesms-tui.log`)
- File paths are sent to KDE Connect via `replyToConversation()` with attachments array
- If attachments don't appear on your phone:
  - Ensure KDE Connect Android app is up to date
  - Check that KDE Connect has storage permissions
  - Verify file paths are absolute and accessible
  - Try sending without message text (just attachment)
  - Check KDE Connect Android logs

### Other
- **Group Messages**: Multitarget (group) messages not explicitly handled
- **MMS Previews**: No thumbnail preview for received attachments (shows filenames only)
- **Inbox Pagination**: Limited to 50 most recent conversations

## Development

To run in development mode with hot reload:

```bash
textual run --dev main.py
```
