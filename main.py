#!/usr/bin/env python3
"""
KDE SMS TUI - A terminal user interface for SMS messaging
Integrates with KDE Connect via D-Bus for real SMS functionality
"""

import glob
import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import (Button, Footer, Input, Label, ListItem, ListView,
                             Static, TextArea)

# Set up logging to file
logging.basicConfig(
    filename='/tmp/kdesms-tui.log',
    level=logging.DEBUG,
    format='%(asctime)s - %(levelname)s - %(message)s'
)


class StatusHeader(Static):
    """Custom header showing KDE Connect device status"""

    device_status = reactive("Not Connected")
    last_refresh = reactive("")

    def compose(self) -> ComposeResult:
        yield Static(id="status-line")

    def on_mount(self) -> None:
        self.update_display()

    def watch_device_status(self, new_status: str) -> None:
        self.update_display()

    def watch_last_refresh(self, new_time: str) -> None:
        self.update_display()

    def update_display(self) -> None:
        status_line = self.query_one("#status-line", Static)
        status_text = f"KDE SMS | Device: {self.device_status}"
        if self.last_refresh:
            status_text += f" | Last refresh: {self.last_refresh}"
        status_line.update(status_text)


class Message:
    """Represents a single SMS message"""
    def __init__(self, sender: str, recipient: str, content: str, timestamp: str = None, uid: int = None, read: bool = True, status: str = "sent"):
        self.sender = sender
        self.recipient = recipient
        self.content = content
        self.timestamp = timestamp or datetime.now().isoformat()
        self.uid = uid  # Unique message ID from KDE Connect
        self.read = read  # Read status
        self.status = status  # Message status: "sending", "sent", "failed"

    def to_dict(self):
        return {
            "sender": self.sender,
            "recipient": self.recipient,
            "content": self.content,
            "timestamp": self.timestamp,
            "uid": self.uid,
            "read": self.read,
            "status": self.status
        }

    @staticmethod
    def from_dict(data):
        return Message(
            data["sender"],
            data["recipient"],
            data["content"],
            data["timestamp"],
            data.get("uid"),  # Optional for backwards compatibility
            data.get("read", True),  # Default to read if not present
            data.get("status", "sent")  # Default to sent if not present
        )


class ContactResolver:
    """Resolves phone numbers to contact names from KDE Connect VCF files"""

    def __init__(self):
        self.phone_to_name = {}
        self._load_contacts()

    def _load_contacts(self):
        """Load contacts from VCF files in ~/.local/share/kpeoplevcard/"""
        vcf_base = Path.home() / '.local' / 'share' / 'kpeoplevcard'

        if not vcf_base.exists():
            return

        # Find all VCF files in kdeconnect-* directories
        vcf_pattern = str(vcf_base / 'kdeconnect-*' / '*.vcf')
        vcf_files = glob.glob(vcf_pattern)

        for vcf_file in vcf_files:
            try:
                with open(vcf_file, 'r', encoding='utf-8') as f:
                    content = f.read()

                # Parse VCF - extract name and phone numbers
                name_match = re.search(r'^FN:(.+)$', content, re.MULTILINE)
                if not name_match:
                    continue

                name = name_match.group(1).strip()

                # Find all phone numbers (TEL fields)
                phone_matches = re.findall(r'^TEL[^:]*:(.+)$', content, re.MULTILINE)

                # Map each phone number to this contact name
                for phone in phone_matches:
                    phone = phone.strip()
                    # Store both normalized and original formats
                    self.phone_to_name[phone] = name
                    # Also store without +1 prefix for US numbers
                    if phone.startswith('+1') and len(phone) == 12:
                        self.phone_to_name[phone[2:]] = name
                    # Store just digits for partial matches
                    digits_only = re.sub(r'\D', '', phone)
                    if len(digits_only) >= 10:
                        self.phone_to_name[digits_only[-10:]] = name

            except Exception as e:
                # Skip files that can't be read
                continue

    def resolve(self, phone_number):
        """Resolve a phone number to a contact name, or return the number if not found"""
        if not phone_number:
            return "Unknown"

        phone_str = str(phone_number).strip()

        # Try exact match first
        if phone_str in self.phone_to_name:
            return self.phone_to_name[phone_str]

        # Try digits-only match
        digits_only = re.sub(r'\D', '', phone_str)
        if len(digits_only) >= 10:
            last_10 = digits_only[-10:]
            if last_10 in self.phone_to_name:
                return self.phone_to_name[last_10]

        # Return original number if no match
        return phone_str


class KDEConnectClient:
    """D-Bus client for KDE Connect integration"""

    def __init__(self):
        # Initialize D-Bus main loop
        DBusGMainLoop(set_as_default=True)

        self.bus = dbus.SessionBus()
        self.device_id = None
        self.device_name = None
        self.conversations_interface = None
        self.conversations_cache = {}
        self.messages_cache = {}  # threadId -> list of messages
        self.message_callbacks = []
        self.conversation_loaded_callbacks = []
        self.pending_conversation_loads = {}  # threadId -> event
        self.messages_loaded_range = {}  # threadId -> {'start': int, 'end': int, 'total': int}

        # Find and connect to a paired device
        self._discover_device()

    def _discover_device(self):
        """Discover available KDE Connect devices with SMS capability"""
        try:
            # Increase timeout to 30 seconds and disable introspection for faster connection
            kdeconnect = self.bus.get_object('org.kde.kdeconnect', '/modules/kdeconnect',
                                            introspect=False)
            kdeconnect_iface = dbus.Interface(kdeconnect, 'org.kde.kdeconnect.daemon')

            devices = kdeconnect_iface.devices(True, True, timeout=30)  # paired and reachable

            for device_id in devices:
                device_path = f'/modules/kdeconnect/devices/{device_id}'
                device = self.bus.get_object('org.kde.kdeconnect', device_path,
                                            introspect=False)
                device_iface = dbus.Interface(device, 'org.kde.kdeconnect.device')

                # Check if device has SMS/conversations plugin
                if device_iface.hasPlugin('kdeconnect_sms', timeout=30):
                    self.device_id = device_id
                    # Get device name as property
                    props = dbus.Interface(device, 'org.freedesktop.DBus.Properties')
                    self.device_name = props.Get('org.kde.kdeconnect.device', 'name', timeout=30)

                    # Get conversations interface from device object
                    self.conversations_interface = dbus.Interface(device, 'org.kde.kdeconnect.device.conversations')

                    # Set up signal listeners
                    self.conversations_interface.connect_to_signal('conversationUpdated', self._on_conversation_updated)
                    self.conversations_interface.connect_to_signal('conversationCreated', self._on_conversation_created)
                    self.conversations_interface.connect_to_signal('conversationLoaded', self._on_conversation_loaded)
                    logging.debug(f"Connected to device {self.device_name}, set up signal listeners")

                    # Request initial conversation list
                    self.conversations_interface.requestAllConversationThreads()
                    logging.debug("Requested all conversation threads")

                    break

        except dbus.DBusException as e:
            print(f"Error connecting to KDE Connect: {e}")
            self.device_id = None

    def _on_conversation_updated(self, conversation_data):
        """Handle incoming message signal from D-Bus"""
        # Parse the conversation data structure
        # Structure: [type, body, addresses, timestamp, read, ?, threadId, ?, ?, attachments]
        try:
            logging.debug(f"Received conversation update signal: {len(conversation_data)} fields")
            if len(conversation_data) < 10:
                logging.debug(f"Insufficient fields in conversation data")
                return

            # Structure from KDE Connect source:
            # [0] = eventField (int32)
            # [1] = body (string)
            # [2] = addresses (list)
            # [3] = timestamp/date (int64) in milliseconds
            # [4] = type (int32) - 1=INBOX/received, 2=SENT
            # [5] = read (int32)
            # [6] = threadID (int64)
            # [7] = uID (int32) - unique message ID
            # [8] = subID (int64)
            # [9] = attachments (list)

            event_field = int(conversation_data[0])
            body = str(conversation_data[1])
            addresses = conversation_data[2]
            timestamp = int(conversation_data[3])
            msg_type = int(conversation_data[4])  # This is the actual type field!
            read_status = int(conversation_data[5])
            thread_id = str(int(conversation_data[6]))
            msg_uid = int(conversation_data[7])  # Unique message ID

            # Get address
            address = str(addresses[0][0]) if addresses and len(addresses) > 0 else 'Unknown'

            # Check if outgoing (types 2,3,4,5,6)
            is_outgoing = msg_type in [2, 3, 4, 5, 6]

            # Log all fields for debugging
            logging.debug(f"Message: thread_id={thread_id}, uID={msg_uid}, type={msg_type} ({'OUTGOING' if is_outgoing else 'INCOMING'})")
            logging.debug(f"  event={event_field}, from={address}, body={body[:50]}, read={read_status}")

            # Create message object
            is_read = bool(read_status)
            if is_outgoing:  # Sent/Outbox/Draft/Failed/Queued
                msg = Message(
                    sender='Me',
                    recipient=address,
                    content=body,
                    timestamp=datetime.fromtimestamp(timestamp / 1000).isoformat(),
                    uid=msg_uid,
                    read=is_read
                )
            else:  # Incoming
                msg = Message(
                    sender=address,
                    recipient='Me',
                    content=body,
                    timestamp=datetime.fromtimestamp(timestamp / 1000).isoformat(),
                    uid=msg_uid,
                    read=is_read
                )

            # Store in cache
            if thread_id not in self.messages_cache:
                self.messages_cache[thread_id] = []

            # Avoid duplicates using uID (like KDE Connect does)
            # This is much more reliable than content/timestamp matching
            duplicate = False
            optimistic_msg_removed = False

            if msg.uid is not None:
                for i, existing_msg in enumerate(self.messages_cache[thread_id]):
                    # Check for duplicate by UID
                    if existing_msg.uid == msg.uid:
                        duplicate = True
                        logging.debug(f"Ignoring duplicate message with uID {msg.uid}")
                        break
                    # Replace optimistic "sending" message with the real one
                    elif (existing_msg.uid is None and
                          existing_msg.status == "sending" and
                          existing_msg.content == msg.content and
                          existing_msg.sender == msg.sender):
                        logging.debug(f"Replacing optimistic message with real message uID={msg.uid}")
                        self.messages_cache[thread_id][i] = msg
                        optimistic_msg_removed = True
                        break

            if not duplicate and not optimistic_msg_removed:
                self.messages_cache[thread_id].append(msg)
                # Keep sorted by timestamp
                self.messages_cache[thread_id].sort(key=lambda m: m.timestamp)
                logging.debug(f"Added message uID={msg.uid} to cache. Thread {thread_id} now has {len(self.messages_cache[thread_id])} messages")
            elif optimistic_msg_removed:
                # Keep sorted by timestamp even when replacing
                self.messages_cache[thread_id].sort(key=lambda m: m.timestamp)
                logging.debug(f"Replaced optimistic message. Thread {thread_id} now has {len(self.messages_cache[thread_id])} messages")

        except Exception as e:
            logging.error(f"Error parsing conversation update: {e}", exc_info=True)

        # Notify all registered callbacks with the raw data
        for callback in self.message_callbacks:
            callback(conversation_data)

    def _on_conversation_created(self, conversation_data):
        """Handle new conversation creation signal"""
        for callback in self.message_callbacks:
            callback(conversation_data)

    def _on_conversation_loaded(self, conversation_id, message_count):
        """Handle conversation loaded signal"""
        for callback in self.conversation_loaded_callbacks:
            callback(conversation_id, message_count)

    def register_message_callback(self, callback):
        """Register a callback for new messages"""
        self.message_callbacks.append(callback)

    def register_conversation_loaded_callback(self, callback):
        """Register a callback for conversation loaded events"""
        self.conversation_loaded_callbacks.append(callback)

    def get_conversations(self, limit=50):
        """Get recent SMS conversations from KDE Connect, sorted by most recent

        Args:
            limit: Maximum number of conversations to return (default: 50)
        """
        if not self.conversations_interface:
            return []

        try:
            # Get active conversations - returns array of dbus.Struct
            conversations = self.conversations_interface.activeConversations()
            logging.debug(f"Got {len(conversations)} total conversations from activeConversations()")

            # Extract thread IDs, addresses, and timestamps
            conv_list = []
            seen = set()  # Track unique conversations

            for conv_struct in conversations:
                # Structure: [type, body, addresses, timestamp, ?, ?, threadId, ?, ?, attachments]
                if len(conv_struct) < 7:
                    continue

                addresses = conv_struct[2]  # Array of address structs
                thread_id = int(conv_struct[6])  # Thread ID
                timestamp = int(conv_struct[3])  # Timestamp in milliseconds

                if addresses and len(addresses) > 0:
                    # Get first address from struct
                    address = str(addresses[0][0])  # Address is first element of struct

                    # Avoid duplicates - keep the most recent
                    if address not in seen:
                        seen.add(address)

                        # Cache the conversation
                        self.conversations_cache[address] = {
                            'thread_id': thread_id,
                            'addresses': addresses,
                            'timestamp': timestamp
                        }

                        conv_list.append({
                            'address': address,
                            'timestamp': timestamp
                        })

            # Sort by timestamp (most recent first)
            conv_list.sort(key=lambda x: x['timestamp'], reverse=True)

            # Limit to most recent conversations
            conv_list = conv_list[:limit]

            logging.debug(f"Returning {len(conv_list)} most recent conversations (limited from total)")

            # Return just the addresses in sorted order
            return [conv['address'] for conv in conv_list]

        except Exception as e:
            logging.error(f"Error fetching conversations: {e}", exc_info=True)
            return []

    def get_messages(self, thread_id, start_index=None, count=None):
        """Get messages for a specific conversation thread with pagination

        Args:
            thread_id: The conversation thread ID
            start_index: Starting index (0 = most recent). If None, uses current loaded range
            count: Number of messages to fetch. If None, defaults to 20 or current loaded count
        """
        if not self.conversations_interface:
            return []

        try:
            thread_id_str = str(thread_id)

            # If no parameters specified, use existing loaded range or default to 20
            if start_index is None or count is None:
                if thread_id_str in self.messages_loaded_range:
                    # Keep the current loaded range
                    current_range = self.messages_loaded_range[thread_id_str]
                    start_index = current_range['start']
                    count = current_range['end'] - current_range['start']
                else:
                    # Default to 20 most recent messages
                    start_index = 0
                    count = 20

            logging.debug(f"Getting messages for thread_id={thread_id}, start={start_index}, count={count}")

            # Request conversation history with pagination
            # requestConversation takes (conversationID, start, end) where start/end are message indices
            try:
                self.conversations_interface.requestConversation(
                    dbus.Int64(int(thread_id)),
                    dbus.Int32(start_index),    # Start index
                    dbus.Int32(start_index + count)   # End index
                )

                # Track what range we've loaded
                if thread_id_str not in self.messages_loaded_range:
                    self.messages_loaded_range[thread_id_str] = {'start': start_index, 'end': start_index + count}
                else:
                    # Extend the range if needed
                    current = self.messages_loaded_range[thread_id_str]
                    current['start'] = min(current['start'], start_index)
                    current['end'] = max(current['end'], start_index + count)

            except Exception as e:
                logging.warning(f"requestConversation failed: {e}")

            # Return cached messages if we have them (will be populated by signals)
            if thread_id_str in self.messages_cache and self.messages_cache[thread_id_str]:
                logging.debug(f"Returning {len(self.messages_cache[thread_id_str])} cached messages")
                return self.messages_cache[thread_id_str]

            logging.debug(f"No cached messages, getting from activeConversations")
            # Get from activeConversations - this gives us at least the most recent message
            conversations = self.conversations_interface.activeConversations()
            messages = []

            for conv_struct in conversations:
                if len(conv_struct) < 7:
                    continue

                conv_thread_id = int(conv_struct[6])

                if conv_thread_id == int(thread_id):
                    msg_type = int(conv_struct[0])
                    body = str(conv_struct[1])
                    addresses = conv_struct[2]
                    timestamp = int(conv_struct[3])

                    address = str(addresses[0][0]) if addresses and len(addresses) > 0 else 'Unknown'

                    if msg_type == 2:  # Sent
                        msg = Message(
                            sender='Me',
                            recipient=address,
                            content=body,
                            timestamp=datetime.fromtimestamp(timestamp / 1000).isoformat()
                        )
                    else:  # Received
                        msg = Message(
                            sender=address,
                            recipient='Me',
                            content=body,
                            timestamp=datetime.fromtimestamp(timestamp / 1000).isoformat()
                        )

                    messages.append(msg)

            # Cache this message if we got it
            if messages and thread_id_str not in self.messages_cache:
                self.messages_cache[thread_id_str] = messages

            return sorted(messages, key=lambda m: m.timestamp)

        except Exception as e:
            logging.error(f"Error fetching messages: {e}", exc_info=True)
            return []

    def load_more_messages(self, thread_id, additional_count=20):
        """Load more older messages for a conversation

        Args:
            thread_id: The conversation thread ID
            additional_count: Number of additional messages to load

        Returns:
            List of all messages including newly loaded ones
        """
        thread_id_str = str(thread_id)

        # Get current loaded range
        if thread_id_str in self.messages_loaded_range:
            current_end = self.messages_loaded_range[thread_id_str]['end']
        else:
            current_end = 20  # Default if not tracked yet

        # Load more messages starting from current end
        return self.get_messages(thread_id, 0, current_end + additional_count)

    def send_message(self, phone_number, message_text, conversation_id=None, attachment_files=None):
        """Send an SMS message via KDE Connect

        Args:
            phone_number: Recipient phone number
            message_text: Message content
            conversation_id: Thread ID if replying to existing conversation
            attachment_files: List of file paths to attach
        """
        if not self.conversations_interface:
            logging.error("No conversations interface available")
            return False

        try:
            logging.debug(f"Attempting to send message: phone={phone_number}, conv_id={conversation_id}, text={message_text[:50]}...")

            # Prepare attachments array - convert paths to file:// URLs
            if attachment_files:
                from pathlib import Path
                file_urls = [Path(path).as_uri() for path in attachment_files]
                attachments = dbus.Array([dbus.String(url) for url in file_urls], signature='v')
                logging.debug(f"Sending with {len(attachment_files)} attachments: {file_urls}")
            else:
                attachments = dbus.Array([], signature='v')

            # If we have a conversation ID, use replyToConversation
            if conversation_id:
                logging.debug(f"Using replyToConversation with ID {conversation_id}")
                try:
                    self.conversations_interface.replyToConversation(
                        dbus.Int64(int(conversation_id)),
                        message_text,
                        attachments,
                        timeout=30
                    )
                    logging.debug("replyToConversation D-Bus call completed")
                except Exception as e:
                    logging.error(f"replyToConversation failed: {e}", exc_info=True)
                    raise

                # Don't manually add to cache - KDE Connect will send it back via conversationUpdated signal
            else:
                # Send to a new contact using sendWithoutConversation
                logging.debug(f"Using sendWithoutConversation to {phone_number}")
                # Use QVariantList (signature='v')
                addresses = dbus.Array([phone_number], signature='v')
                try:
                    self.conversations_interface.sendWithoutConversation(
                        addresses,
                        message_text,
                        attachments,
                        timeout=30
                    )
                    logging.debug("sendWithoutConversation D-Bus call completed")
                except Exception as e:
                    logging.error(f"sendWithoutConversation failed: {e}", exc_info=True)
                    raise

            logging.info("Message sent via D-Bus successfully")
            return True

        except dbus.DBusException as e:
            logging.error(f"D-Bus error sending message: {e}")
            print(f"Error sending message: {e}")
            return False
        except Exception as e:
            logging.error(f"Unexpected error sending message: {e}", exc_info=True)
            return False

    def is_connected(self):
        """Check if connected to a KDE Connect device"""
        return self.device_id is not None


class MessageStore:
    """Simple JSON-based message storage"""
    def __init__(self, filepath: str = "messages.json"):
        self.filepath = filepath
        self.messages = []
        self.load()

    def load(self):
        """Load messages from JSON file"""
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, 'r') as f:
                    data = json.load(f)
                    self.messages = [Message.from_dict(m) for m in data]
            except (json.JSONDecodeError, KeyError):
                self.messages = []

    def save(self):
        """Save messages to JSON file"""
        with open(self.filepath, 'w') as f:
            json.dump([m.to_dict() for m in self.messages], f, indent=2)

    def add_message(self, message: Message):
        """Add a new message"""
        self.messages.append(message)
        self.save()

    def get_conversations(self, current_user: str):
        """Get list of unique conversation partners"""
        contacts = set()
        for msg in self.messages:
            if msg.sender == current_user:
                contacts.add(msg.recipient)
            elif msg.recipient == current_user:
                contacts.add(msg.sender)
        return sorted(list(contacts))

    def get_messages_with(self, user1: str, user2: str):
        """Get all messages between two users"""
        return [m for m in self.messages
                if (m.sender == user1 and m.recipient == user2) or
                   (m.sender == user2 and m.recipient == user1)]


class MessageInput(TextArea):
    """Custom TextArea for message input with Enter to send"""

    def on_key(self, event):
        """Override key handling for Enter to send"""
        # Handle plain Enter key (not Shift+Enter) to send message
        if event.key == "enter":
            # Prevent default Enter behavior (new line)
            event.stop()
            event.prevent_default()

            # Trigger send action in the app
            if self.app:
                # Use call_next to run async method
                self.app.call_next(self.app.send_current_message)
            return

        # For Shift+Enter, we want a newline
        # The shift+enter key comes as a different key string
        if event.key == "shift+enter":
            # Let the default TextArea handle this for newline
            return

        # For all other keys, let parent handle them normally


class ConversationList(ListView):
    """Widget showing the inbox/conversation list"""
    pass


class MessageView(VerticalScroll):
    """Widget showing messages in a conversation with integrated input"""

    can_focus = True  # Allow this widget to receive focus

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.current_contact = None
        self.current_thread_id = None
        self.contact_resolver = None
        self.kdeconnect_client = None
        self.loading_more = False
        self.last_scroll_y = 0

    def compose(self) -> ComposeResult:
        yield Static("Select a contact from the inbox to view messages", id="message-container")
        yield Static("", id="attachments-display")  # Display attached files
        with Container(id="message-input-container"):
            with Horizontal(id="message-input-row"):
                yield MessageInput(placeholder="Type your message here... (Enter to send, Shift+Enter for new line)", id="message-input")
                with Vertical(id="button-column"):
                    yield Button("Send", id="send-button", variant="primary")
                    yield Button("📎", id="attach-button", variant="default")

    def on_mount(self) -> None:
        """Set up scroll event watching"""
        # Use a timer to periodically check scroll position
        self.set_interval(0.1, self.check_scroll_position)

    def check_scroll_position(self) -> None:
        """Check scroll position to load more messages when near top"""
        try:
            current_scroll_y = self.scroll_y

            # Detect if user is scrolling up near the top
            if current_scroll_y < self.last_scroll_y:  # Scrolling up
                if current_scroll_y < 100 and not self.loading_more and self.current_thread_id:
                    # Near the top, load more messages
                    self.load_more_history()

            self.last_scroll_y = current_scroll_y
        except Exception as e:
            # Silently ignore errors (e.g., if widget is not mounted)
            pass

    def load_more_history(self):
        """Load more historical messages for the current conversation"""
        if not self.kdeconnect_client or not self.current_thread_id or self.loading_more:
            return

        self.loading_more = True
        logging.debug(f"Loading more messages for thread {self.current_thread_id}")

        try:
            # Load 20 more messages
            messages = self.kdeconnect_client.load_more_messages(self.current_thread_id, 20)

            if messages:
                # Update the display with all messages
                self.update_messages(
                    messages,
                    "Me",
                    self.current_contact,
                    self.contact_resolver,
                    scroll_to_bottom=False  # Don't scroll to bottom when loading history
                )
        finally:
            self.loading_more = False

    def update_messages(self, messages: list[Message], current_user: str, contact: str, contact_resolver=None, scroll_to_bottom=True):
        """Update the message display

        Args:
            messages: List of messages to display
            current_user: Current user identifier
            contact: Contact name/number
            contact_resolver: Resolver for contact names
            scroll_to_bottom: Whether to scroll to bottom after update
        """
        self.current_contact = contact
        self.contact_resolver = contact_resolver
        container = self.query_one("#message-container", Static)

        if not messages:
            container.update(f"No messages with {contact}")
            if scroll_to_bottom:
                self.scroll_end(animate=False)
            return

        # Format messages
        output = []
        for msg in messages:
            time = datetime.fromisoformat(msg.timestamp).strftime("%H:%M")
            if msg.sender == current_user:
                # Add status indicator for outgoing messages
                status_indicator = ""
                if msg.status == "sending":
                    status_indicator = " [dim italic](sending...)[/]"
                elif msg.status == "failed":
                    status_indicator = " [red bold](failed)[/]"
                output.append(f"[bold cyan]{time} You:[/] {msg.content}{status_indicator}")
            else:
                # Resolve sender phone number to contact name
                sender_name = contact_resolver.resolve(msg.sender) if contact_resolver else msg.sender
                output.append(f"[bold green]{time} {sender_name}:[/] {msg.content}")

        container.update("\n".join(output))

        # Scroll to bottom to show newest messages (unless loading history)
        if scroll_to_bottom:
            self.call_after_refresh(self.scroll_end)


class KDESMSApp(App):
    """KDE SMS TUI Application"""

    CSS = """
    Screen {
        layout: vertical;
    }

    #status-header {
        dock: top;
        height: 1;
        background: $accent;
        color: $text;
        padding: 0 1;
    }

    #status-line {
        width: 100%;
        content-align: left middle;
    }

    #main-container {
        layout: horizontal;
        height: 1fr;
    }

    #inbox-pane {
        width: 30;
        border: solid $accent;
        padding: 0;
    }

    #recipient-input-container {
        width: 100%;
        height: 3;
        border-bottom: solid $accent;
        padding: 0 1;
    }

    #recipient-input {
        width: 1fr;
        margin: 0;
    }

    #conversation-pane {
        width: 1fr;
        border: solid $primary;
        padding: 0;
    }

    #message-container {
        padding: 1;
    }

    MessageView {
        height: 1fr;
        overflow-y: auto;
        padding: 1;
    }

    #message-input-container {
        width: 100%;
        height: auto;
        border-top: solid $primary;
        padding: 1;
        background: $surface;
    }

    #message-input-row {
        width: 100%;
        height: auto;
    }

    #message-input {
        width: 1fr;
        height: 5;
        min-height: 5;
        max-height: 10;
    }

    #button-column {
        height: auto;
        width: auto;
        margin-left: 1;
    }

    #send-button {
        width: auto;
        height: 3;
    }

    #attach-button {
        width: auto;
        height: 3;
        margin-top: 1;
    }

    ConversationList {
        height: 1fr;
    }

    ListView {
        background: $surface;
    }

    ListItem {
        padding: 0 1;
    }

    ListItem:hover {
        background: $accent 20%;
    }

    ListItem.--highlight {
        background: $accent;
    }
    """

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", priority=True),
        Binding("ctrl+r", "refresh", "Refresh", priority=True),
        Binding("ctrl+l", "refresh_conversation", "Refresh Conversation", priority=True),
        Binding("ctrl+a", "attach_file", "Attach File", priority=True),
        Binding("m", "focus_messages", "Focus Messages"),
        Binding("i", "focus_input", "Focus Input"),
        Binding("n", "new_message", "New Message"),
        Binding("g", "inbox_top", "Jump to Top"),
        Binding("G", "inbox_bottom", "Jump to Bottom"),
    ]

    TITLE = "KDE SMS - Terminal UI"

    def __init__(self):
        super().__init__()
        self.kdeconnect = KDEConnectClient()
        self.contact_resolver = ContactResolver()
        self.current_user = "Me"  # Default user
        self.selected_contact = None
        self.selected_thread_id = None
        self.last_refresh_time = None
        self.attachments = []  # List of file paths to attach
        self.unread_status_file = Path("/tmp/kdesms-unread-count")

        # Start D-Bus event loop in a separate thread
        self.dbus_thread = None
        if self.kdeconnect.is_connected():
            self.dbus_thread = threading.Thread(target=self._run_dbus_loop, daemon=True)
            self.dbus_thread.start()

    def _run_dbus_loop(self):
        """Run the D-Bus/GLib main loop in a background thread"""
        logging.debug("Starting GLib main loop for D-Bus signals")
        loop = GLib.MainLoop()
        loop.run()
        logging.debug("GLib main loop stopped")

    def compose(self) -> ComposeResult:
        yield StatusHeader(id="status-header")

        with Container(id="main-container"):
            with Vertical(id="inbox-pane"):
                with Container(id="recipient-input-container"):
                    yield Input(placeholder="To: (contact or number)", id="recipient-input")
                yield ConversationList(id="conversation-list")

            with Vertical(id="conversation-pane"):
                yield MessageView(id="message-view")

        yield Footer()

    def on_mount(self) -> None:
        """Initialize the app when mounted"""
        self.update_status()
        self.refresh_inbox()

        # Pass KDE Connect client to message view for loading more messages
        message_view = self.query_one("#message-view", MessageView)
        message_view.kdeconnect_client = self.kdeconnect

        # Auto-select first conversation
        inbox = self.query_one("#conversation-list", ConversationList)
        if len(inbox) > 0:
            inbox.index = 0
            # Trigger selection event
            first_item = inbox._nodes[0] if inbox._nodes else None
            if first_item:
                inbox.action_select_cursor()

        self.query_one("#message-input", MessageInput).focus()

        # Register callback for incoming messages
        if self.kdeconnect.is_connected():
            self.kdeconnect.register_message_callback(self._on_new_message)

    def update_status(self):
        """Update the status header with device and refresh info"""
        status_header = self.query_one("#status-header", StatusHeader)

        if self.kdeconnect.is_connected():
            device_name = self.kdeconnect.device_name or "Unknown Device"
            status_header.device_status = f"✓ {device_name}"
        else:
            status_header.device_status = "✗ Not Connected"

        if self.last_refresh_time:
            status_header.last_refresh = self.last_refresh_time.strftime("%H:%M:%S")
        else:
            status_header.last_refresh = "Never"

    def _on_new_message(self, conversation_data):
        """Handle incoming message notification from D-Bus"""
        # Only refresh for genuinely new messages (not historical message loading)
        # Check if this is a recent message (within last 5 seconds)
        try:
            if len(conversation_data) >= 7:
                timestamp = int(conversation_data[3])  # milliseconds
                message_age = (datetime.now().timestamp() * 1000) - timestamp

                # Only refresh if message is less than 5 seconds old (likely a new message)
                # This prevents old messages from triggering updates
                if message_age < 5000:  # 5 seconds in milliseconds
                    thread_id = str(int(conversation_data[6]))

                    # Update unread count
                    self.update_unread_count()

                    # Only refresh the view if we're viewing this conversation
                    # Don't refresh the inbox list to prevent flickering
                    if self.selected_thread_id and thread_id == str(self.selected_thread_id):
                        messages = self.kdeconnect.get_messages(self.selected_thread_id)
                        message_view = self.query_one("#message-view", MessageView)
                        self.call_from_thread(
                            message_view.update_messages,
                            messages,
                            self.current_user,
                            self.selected_contact,
                            self.contact_resolver,
                            True  # scroll_to_bottom
                        )
                else:
                    logging.debug(f"Ignoring old message (age: {message_age/1000:.1f}s)")
        except (IndexError, ValueError, TypeError, AttributeError) as e:
            logging.debug(f"Error checking message age: {e}")

    async def send_current_message(self):
        """Send the message currently in the input field"""
        if not self.kdeconnect.is_connected():
            logging.error("Cannot send message: KDE Connect not connected")
            return

        recipient_input = self.query_one("#recipient-input", Input)
        message_input = self.query_one("#message-input", MessageInput)

        recipient = recipient_input.value.strip()
        content = message_input.text.strip()

        # Check if either selected_contact or recipient is available
        if not self.selected_contact and not recipient:
            logging.debug("No recipient selected or entered")
            return

        # Use selected_contact if recipient input is empty or matches
        if self.selected_contact and (not recipient or recipient == self.selected_contact):
            recipient = self.selected_contact

        if not content and not self.attachments:
            logging.debug(f"Cannot send: empty message and no attachments")
            return

        logging.info(f"Sending message to {recipient}: {content[:50]}... with {len(self.attachments)} attachments")

        # Create optimistic message with "sending" status
        optimistic_msg = Message(
            sender='Me',
            recipient=recipient,
            content=content,
            timestamp=datetime.now().isoformat(),
            uid=None,  # Will be set when message comes back from KDE Connect
            read=True,
            status="sending"
        )

        # Add to cache immediately for optimistic UI update
        thread_id_str = str(self.selected_thread_id) if self.selected_thread_id else None
        if thread_id_str and thread_id_str in self.kdeconnect.messages_cache:
            self.kdeconnect.messages_cache[thread_id_str].append(optimistic_msg)
            # Update the UI immediately
            messages = self.kdeconnect.messages_cache[thread_id_str]
            message_view = self.query_one("#message-view", MessageView)
            display_name = self.contact_resolver.resolve(recipient)
            message_view.update_messages(messages, self.current_user, display_name, self.contact_resolver, scroll_to_bottom=True)

        # Clear input and attachments immediately
        message_input.text = ""
        attachments_to_send = self.attachments.copy()
        self.attachments = []
        self.update_attachments_display()

        # Send message via KDE Connect with attachments
        success = self.kdeconnect.send_message(
            recipient,
            content,
            self.selected_thread_id,
            attachment_files=attachments_to_send if attachments_to_send else None
        )

        if success:
            logging.info("Message sent successfully - waiting for confirmation from KDE Connect")
            # Message status will be updated to "sent" when it comes back via _on_new_message
        else:
            logging.error("Failed to send message")
            # Mark the optimistic message as failed
            if thread_id_str and thread_id_str in self.kdeconnect.messages_cache:
                # Find and update the optimistic message
                for msg in self.kdeconnect.messages_cache[thread_id_str]:
                    if msg.uid is None and msg.content == content and msg.status == "sending":
                        msg.status = "failed"
                        # Update the UI to show failed status
                        messages = self.kdeconnect.messages_cache[thread_id_str]
                        message_view = self.query_one("#message-view", MessageView)
                        display_name = self.contact_resolver.resolve(recipient)
                        message_view.update_messages(messages, self.current_user, display_name, self.contact_resolver, scroll_to_bottom=True)
                        break

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle button clicks"""
        if event.button.id == "send-button":
            # Run the async send method
            self.call_next(self.send_current_message)
        elif event.button.id == "attach-button":
            # Open file picker
            self.action_attach_file()

    def refresh_inbox(self):
        """Refresh the inbox conversation list"""
        self.last_refresh_time = datetime.now()
        self.update_status()

        if not self.kdeconnect.is_connected():
            inbox = self.query_one("#conversation-list", ConversationList)
            inbox.clear()
            item = ListItem(Label("KDE Connect not connected"))
            item.contact = None
            inbox.append(item)
            return

        conversations = self.kdeconnect.get_conversations()
        inbox = self.query_one("#conversation-list", ConversationList)
        inbox.clear()

        if not conversations:
            item = ListItem(Label("No conversations yet"))
            item.contact = None
            inbox.append(item)
        else:
            for phone_number in conversations:
                # Resolve phone number to contact name
                contact_name = self.contact_resolver.resolve(phone_number)

                # Display name if available, otherwise show number
                display_name = contact_name

                item = ListItem(Label(display_name))
                item.contact = phone_number  # Store phone number for sending messages
                item.display_name = contact_name  # Store display name for reference
                inbox.append(item)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Handle selection of a conversation from the inbox"""
        # Get contact from the stored attribute
        contact = getattr(event.item, 'contact', None)
        display_name = getattr(event.item, 'display_name', contact)

        if not contact:
            return

        self.selected_contact = contact

        # Get thread ID from cache
        if contact in self.kdeconnect.conversations_cache:
            thread_id = self.kdeconnect.conversations_cache[contact]['thread_id']
            self.selected_thread_id = thread_id

            message_view = self.query_one("#message-view", MessageView)

            # Set thread_id in message view for pagination
            message_view.current_thread_id = thread_id

            # Show loading message immediately
            message_view.query_one("#message-container", Static).update(f"Loading messages from {display_name}...")

            # Fetch messages for this thread (only recent 20 messages initially)
            messages = self.kdeconnect.get_messages(thread_id, start_index=0, count=20)

            # Mark all messages in this conversation as read
            self.mark_conversation_as_read(thread_id)

            # Update view with whatever we have (may be empty initially)
            # Use display name for better UX in message view
            message_view.update_messages(messages, self.current_user, display_name, self.contact_resolver, scroll_to_bottom=True)

            # Update recipient input with phone number (for sending)
            recipient_input = self.query_one("#recipient-input", Input)
            recipient_input.value = contact

    def on_key(self, event) -> None:
        """Global key handler for auto-scroll"""
        message_input = self.query_one("#message-input", MessageInput)
        message_view = self.query_one("#message-view", MessageView)

        # Auto-scroll to bottom when typing in message input
        if message_input.has_focus and event.is_printable:
            self.call_after_refresh(message_view.scroll_end)

    def action_new_message(self) -> None:
        """Focus on the recipient input for a new message"""
        recipient_input = self.query_one("#recipient-input", Input)
        recipient_input.value = ""
        recipient_input.focus()

    def action_inbox_top(self) -> None:
        """Jump to top - works for both inbox and message view depending on focus"""
        focused = self.focused
        message_view = self.query_one("#message-view", MessageView)
        inbox = self.query_one("#conversation-list", ConversationList)

        # Check if the focused widget is the message view or any of its descendants
        current = focused
        is_in_message_view = False
        while current is not None:
            if current == message_view:
                is_in_message_view = True
                break
            current = current.parent

        # If message view or its children have focus, scroll to top of messages
        if is_in_message_view:
            message_view.scroll_home(animate=False)
        # Otherwise, jump to top of inbox
        else:
            if len(inbox) > 0:
                inbox.index = 0
                inbox.action_select_cursor()

    def action_inbox_bottom(self) -> None:
        """Jump to bottom - works for both inbox and message view depending on focus"""
        focused = self.focused
        message_view = self.query_one("#message-view", MessageView)
        inbox = self.query_one("#conversation-list", ConversationList)

        # Check if the focused widget is the message view or any of its descendants
        current = focused
        is_in_message_view = False
        while current is not None:
            if current == message_view:
                is_in_message_view = True
                break
            current = current.parent

        # If message view or its children have focus, scroll to bottom of messages
        if is_in_message_view:
            message_view.scroll_end(animate=False)
        # Otherwise, jump to bottom of inbox
        else:
            if len(inbox) > 0:
                inbox.index = len(inbox) - 1
                inbox.action_select_cursor()

    def action_refresh(self) -> None:
        """Manually refresh the inbox and current conversation"""
        self.refresh_inbox()
        # Refresh current conversation if one is selected
        if self.selected_contact and self.selected_thread_id:
            # Clear the cache for this conversation to force fresh fetch
            thread_id_str = str(self.selected_thread_id)
            if thread_id_str in self.kdeconnect.messages_cache:
                del self.kdeconnect.messages_cache[thread_id_str]
            if thread_id_str in self.kdeconnect.messages_loaded_range:
                del self.kdeconnect.messages_loaded_range[thread_id_str]

            messages = self.kdeconnect.get_messages(self.selected_thread_id, start_index=0, count=20)
            message_view = self.query_one("#message-view", MessageView)
            display_name = self.contact_resolver.resolve(self.selected_contact)
            message_view.update_messages(messages, self.current_user, display_name, self.contact_resolver, scroll_to_bottom=True)

    async def action_refresh_conversation(self) -> None:
        """Refresh just the current conversation"""
        if self.selected_contact and self.selected_thread_id:
            logging.info(f"Refreshing conversation for {self.selected_contact}, thread {self.selected_thread_id}")
            # Keep track of how many messages were loaded before
            thread_id_str = str(self.selected_thread_id)
            previous_count = 20  # Default
            if thread_id_str in self.kdeconnect.messages_loaded_range:
                previous_range = self.kdeconnect.messages_loaded_range[thread_id_str]
                previous_count = previous_range['end'] - previous_range['start']
                logging.debug(f"Previous loaded count: {previous_count}")

            # Clear the cache for this conversation to force fresh fetch
            if thread_id_str in self.kdeconnect.messages_cache:
                del self.kdeconnect.messages_cache[thread_id_str]
                logging.debug(f"Cleared message cache for thread {thread_id_str}")
            if thread_id_str in self.kdeconnect.messages_loaded_range:
                del self.kdeconnect.messages_loaded_range[thread_id_str]
                logging.debug(f"Cleared loaded range for thread {thread_id_str}")

            # Request the same number of messages we had before (or at least 20)
            self.kdeconnect.get_messages(self.selected_thread_id, start_index=0, count=max(previous_count, 20))

            # Wait a bit for D-Bus signals to populate the cache
            import asyncio
            await asyncio.sleep(0.5)

            # Now get the messages from cache
            messages = self.kdeconnect.get_messages(self.selected_thread_id, start_index=0, count=max(previous_count, 20))
            logging.debug(f"Got {len(messages)} messages after refresh")
            message_view = self.query_one("#message-view", MessageView)
            display_name = self.contact_resolver.resolve(self.selected_contact)
            message_view.update_messages(messages, self.current_user, display_name, self.contact_resolver, scroll_to_bottom=True)
        else:
            logging.warning("Cannot refresh: no conversation selected")

    def action_focus_messages(self) -> None:
        """Focus on the message view area so you can scroll"""
        message_view = self.query_one("#message-view", MessageView)
        message_view.focus()

    def action_focus_input(self) -> None:
        """Focus on the message input field"""
        message_input = self.query_one("#message-input", MessageInput)
        message_input.focus()

    def action_attach_file(self) -> None:
        """Open yazi file picker to select files to attach"""
        import tempfile
        import os
        import subprocess

        # Create a temp file to store yazi's output
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            chosen_file_path = f.name

        try:
            # Check if we're in tmux
            in_tmux = os.environ.get('TMUX') is not None

            if in_tmux:
                # Use tmux popup for a cleaner experience
                cmd = f"tmux popup -w 90% -h 90% -E 'yazi --chooser-file={chosen_file_path}'"
                with self.suspend():
                    os.system(cmd)
            else:
                # Fall back to suspending the app
                with self.suspend():
                    os.system(f"yazi --chooser-file={chosen_file_path}")

            # Read the chosen file path
            if os.path.exists(chosen_file_path):
                with open(chosen_file_path, 'r') as f:
                    selected_file = f.read().strip()

                if selected_file and os.path.exists(selected_file):
                    # Add to attachments list
                    self.attachments.append(selected_file)
                    logging.info(f"Attached file: {selected_file}")

                    # Update the attachments display
                    self.update_attachments_display()
                else:
                    logging.debug("No file selected or file doesn't exist")
        finally:
            # Clean up temp file
            if os.path.exists(chosen_file_path):
                os.remove(chosen_file_path)

    def update_attachments_display(self) -> None:
        """Update the UI to show currently attached files"""
        message_view = self.query_one("#message-view", MessageView)
        attachments_display = message_view.query_one("#attachments-display", Static)

        if self.attachments:
            import os
            filenames = [os.path.basename(path) for path in self.attachments]
            display_text = f"[yellow]Attached ({len(self.attachments)}):[/] " + ", ".join(filenames)
            attachments_display.update(display_text)
        else:
            attachments_display.update("")

    def mark_conversation_as_read(self, thread_id: int) -> None:
        """Mark all messages in a conversation as read"""
        thread_id_str = str(thread_id)
        if thread_id_str in self.kdeconnect.messages_cache:
            for msg in self.kdeconnect.messages_cache[thread_id_str]:
                if msg.sender != 'Me':
                    msg.read = True
            # Update unread count after marking as read
            self.update_unread_count()
            logging.debug(f"Marked conversation {thread_id} as read")

    def update_unread_count(self) -> None:
        """Count unread messages and update tmux status file"""
        try:
            # Count unread incoming messages across all conversations
            unread_count = 0
            for thread_id, messages in self.kdeconnect.messages_cache.items():
                for msg in messages:
                    # Only count incoming unread messages
                    if msg.sender != 'Me' and not msg.read:
                        unread_count += 1

            self.unread_status_file.write_text(str(unread_count))
            logging.debug(f"Updated unread count: {unread_count}")
        except Exception as e:
            logging.error(f"Error updating unread count: {e}")

    def action_quit(self) -> None:
        """Quit the application"""
        # Clear unread indicator on exit
        try:
            self.unread_status_file.write_text("0")
        except:
            pass
        self.exit()


def main():
    app = KDESMSApp()
    app.run()


if __name__ == "__main__":
    main()
