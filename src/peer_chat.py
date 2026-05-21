#!/usr/bin/env python3
"""
Peer Chat - Two-person direct conversation
MVP for Constellation Chat system

Usage:
  python3 peer_chat.py chat --from vesper --to perplexity --sessions <v_id>,<p_id>
  python3 peer_chat.py send --from vesper --to perplexity --session-id <id> --message "Hello!"
  python3 peer_chat.py preflight vesper perplexity
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
import yaml

# Import shared utilities
sys.path.insert(0, '/Users/olenahoncharova/Documents/constellation/.system/session-tools')
from cc_session import generate_uuid, generate_message_id, current_timestamp

# Find config relative to script location
SCRIPT_DIR = Path(__file__).parent.parent
CONFIG_FILE = SCRIPT_DIR / "configs" / "participants.yaml"
LOGS_DIR = SCRIPT_DIR / "logs"


def load_participants() -> dict:
    """Load participant configurations."""
    if not CONFIG_FILE.exists():
        print(f"Config not found: {CONFIG_FILE}", file=sys.stderr)
        sys.exit(1)

    with open(CONFIG_FILE) as f:
        config = yaml.safe_load(f)

    return config.get("participants", {})


def get_participant(name: str, participants: dict) -> dict:
    """Get participant config by name (case-insensitive)."""
    name_lower = name.lower()
    if name_lower not in participants:
        print(f"Unknown participant: {name}", file=sys.stderr)
        print(f"Available: {', '.join(participants.keys())}", file=sys.stderr)
        sys.exit(1)
    return participants[name_lower]


def find_session_file(participant: dict, session_id: str) -> Path | None:
    """Find the session JSONL file for a participant."""
    home = Path(participant["home"])

    # Claude Code stores sessions in .claude/projects/-<path-encoded>/
    claude_dir = Path(participant.get("system_home", participant["home"])) / ".claude"

    # Search for the session file
    for projects_dir in claude_dir.glob("projects/*"):
        session_file = projects_dir / f"{session_id}.jsonl"
        if session_file.exists():
            return session_file

    return None


def get_last_uuid(session_file: Path) -> str | None:
    """Get the last UUID from a session file."""
    last_uuid = None

    with open(session_file, 'r') as f:
        for line in f:
            try:
                obj = json.loads(line.strip())
                if "uuid" in obj:
                    last_uuid = obj["uuid"]
            except:
                continue

    return last_uuid


def write_message_to_session(
    session_file: Path,
    sender_name: str,
    message: str,
    session_id: str
) -> tuple[bool, str]:
    """
    Write a message directly to a session JSONL file.

    Returns:
        (success: bool, new_uuid_or_error: str)
    """
    try:
        # Get last UUID for chaining
        parent_uuid = get_last_uuid(session_file)
        if not parent_uuid:
            return False, "Could not find last UUID in session"

        # Generate new IDs
        new_uuid = generate_uuid()
        prompt_id = generate_uuid()

        # Build the message object
        msg_obj = {
            "parentUuid": parent_uuid,
            "isSidechain": False,
            "promptId": prompt_id,
            "type": "user",
            "message": {
                "role": "user",
                "content": f"[{sender_name}]: {message}"
            },
            "uuid": new_uuid,
            "timestamp": current_timestamp(),
            "permissionMode": "default",
            "userType": "external",
            "sessionId": session_id
        }

        # Append to file
        with open(session_file, 'a') as f:
            f.write(json.dumps(msg_obj, ensure_ascii=False) + '\n')

        return True, new_uuid

    except Exception as e:
        return False, f"Error writing message: {e}"


def write_system_reminder(
    session_file: Path,
    content: str,
    session_id: str
) -> tuple[bool, str]:
    """
    Write a system-reminder to a session file.

    Returns:
        (success: bool, new_uuid_or_error: str)
    """
    try:
        parent_uuid = get_last_uuid(session_file)
        if not parent_uuid:
            return False, "Could not find last UUID in session"

        new_uuid = generate_uuid()

        reminder_obj = {
            "parentUuid": parent_uuid,
            "type": "system",
            "subtype": "reminder",
            "content": content,
            "uuid": new_uuid,
            "timestamp": current_timestamp(),
            "sessionId": session_id
        }

        with open(session_file, 'a') as f:
            f.write(json.dumps(reminder_obj, ensure_ascii=False) + '\n')

        return True, new_uuid

    except Exception as e:
        return False, f"Error writing reminder: {e}"


def send_message(
    sender_name: str,
    recipient: dict,
    session_id: str,
    message: str,
    timeout: int = 180
) -> tuple[bool, str]:
    """
    Send a message to a recipient via claude --resume.

    Returns:
        (success: bool, response_or_error: str)
    """
    if recipient.get("type") == "human":
        return False, "Cannot send bash message to human participant"

    home = recipient["home"]
    system_home = recipient.get("system_home", home)

    # Format message with sender prefix
    formatted_message = f"[{sender_name}]: {message}"

    # Build command
    cmd = f'cd {home} && HOME={system_home} claude --resume {session_id} -p "{formatted_message}"'

    print(f"[{current_timestamp()[:19]}] Sending to {recipient['name']}...")

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "HOME": system_home}
        )

        if result.returncode == 0:
            return True, result.stdout.strip()
        else:
            return False, f"Error (code {result.returncode}): {result.stderr.strip()}"

    except subprocess.TimeoutExpired:
        return False, f"Timeout ({timeout}s) - recipient may still be processing"
    except Exception as e:
        return False, f"Exception: {e}"


def log_message(
    log_file: Path,
    sender: str,
    recipient: str,
    message: str,
    success: bool,
    response: str
):
    """Append message to conversation log."""
    log_file.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": current_timestamp(),
        "sender": sender,
        "recipient": recipient,
        "message": message,
        "success": success,
        "response_preview": response[:200] if response else None
    }

    with open(log_file, 'a') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def inject_message(
    sender_name: str,
    recipient: dict,
    session_id: str,
    message: str
) -> tuple[bool, str]:
    """
    Inject a message into a session without waiting for response.
    Used to deliver responses back to the original sender.

    Returns:
        (success: bool, error_or_empty: str)
    """
    if recipient.get("type") == "human":
        return False, "Cannot inject message to human participant"

    home = recipient["home"]
    system_home = recipient.get("system_home", home)

    # Format message with sender prefix
    formatted_message = f"[{sender_name}]: {message}"

    # Escape for bash - handle quotes and special chars
    escaped_message = formatted_message.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')

    # Build command - use -p to send and immediately exit
    cmd = f'cd {home} && HOME={system_home} claude --resume {session_id} -p "{escaped_message}" --allowedTools "" 2>&1 | head -1'

    print(f"[{current_timestamp()[:19]}] Injecting to {recipient['name']}...")

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "HOME": system_home}
        )

        # We don't care about the response here - just delivery
        return True, ""

    except subprocess.TimeoutExpired:
        return False, "Timeout during injection"
    except Exception as e:
        return False, f"Exception: {e}"


def exchange(
    sender: dict,
    sender_session_id: str,
    recipient: dict,
    recipient_session_id: str,
    message: str,
    timeout: int = 180
) -> tuple[bool, str]:
    """
    Bidirectional message exchange:
    1. Send message from sender to recipient
    2. Get recipient's response
    3. Inject response back into sender's session as user message

    Returns:
        (success: bool, response_or_error: str)
    """
    # Step 1: Send to recipient and get response
    success, response = send_message(
        sender_name=sender["name"],
        recipient=recipient,
        session_id=recipient_session_id,
        message=message,
        timeout=timeout
    )

    if not success:
        return False, f"Failed to send: {response}"

    # Step 2: Inject response back to sender
    # Extract just the text response (skip metrics lines if present)
    response_text = response.strip()

    inject_success, inject_error = inject_message(
        sender_name=recipient["name"],
        recipient=sender,
        session_id=sender_session_id,
        message=response_text
    )

    if not inject_success:
        return False, f"Response received but injection failed: {inject_error}"

    return True, response_text


def run_chat_round(
    initiator: dict,
    initiator_session_id: str,
    initiator_session_file: Path,
    responder: dict,
    responder_session_id: str,
    responder_session_file: Path,
    message: str,
    timeout: int = 180
) -> tuple[bool, str]:
    """
    Execute one round of chat:
    1. Write initiator's message to responder's session (JSONL)
    2. Send bash trigger to responder to get response
    3. Write responder's response to initiator's session (JSONL)
    4. Return response for logging

    Returns:
        (success: bool, response_or_error: str)
    """
    # Step 1: Write message to responder's session
    success, result = write_message_to_session(
        responder_session_file,
        initiator["name"],
        message,
        responder_session_id
    )

    if not success:
        return False, f"Failed to write to responder's session: {result}"

    print(f"[{current_timestamp()[:19]}] Wrote message to {responder['name']}'s session")

    # Step 2: Send bash trigger to responder
    home = responder["home"]
    system_home = responder.get("system_home", home)

    # Use a minimal trigger message
    trigger = f"[CHAT_TRIGGER]: Please respond to the message above from {initiator['name']}."

    cmd = f'cd {home} && HOME={system_home} claude --resume {responder_session_id} -p "{trigger}"'

    print(f"[{current_timestamp()[:19]}] Triggering {responder['name']}...")

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "HOME": system_home}
        )

        if result.returncode != 0:
            return False, f"Trigger failed: {result.stderr}"

        response = result.stdout.strip()

    except subprocess.TimeoutExpired:
        return False, f"Timeout waiting for {responder['name']}"
    except Exception as e:
        return False, f"Exception: {e}"

    print(f"[{current_timestamp()[:19]}] Got response from {responder['name']}")

    # Step 3: Write response to initiator's session
    success, result = write_message_to_session(
        initiator_session_file,
        responder["name"],
        response,
        initiator_session_id
    )

    if not success:
        return False, f"Failed to write response to initiator's session: {result}"

    print(f"[{current_timestamp()[:19]}] Wrote response to {initiator['name']}'s session")

    return True, response


def start_chat_async(
    participant_a: dict,
    session_a: str,
    participant_b: dict,
    session_b: str,
    initial_message: str,
    timeout: int = 180
) -> None:
    """
    Start a peer chat session ASYNCHRONOUSLY.

    1. Returns immediately with "Chat started"
    2. Forks background process to handle the exchange
    3. Background process writes response with correct parentUuid
    """
    # Find session files first (validation)
    session_file_a = find_session_file(participant_a, session_a)
    session_file_b = find_session_file(participant_b, session_b)

    if not session_file_a:
        print(f"[ERROR] Could not find session file for {participant_a['name']}", file=sys.stderr)
        sys.exit(1)

    if not session_file_b:
        print(f"[ERROR] Could not find session file for {participant_b['name']}", file=sys.stderr)
        sys.exit(1)

    # Fork to background
    pid = os.fork()

    if pid > 0:
        # Parent process - return immediately
        print(f"Chat started in background (PID {pid})")
        print(f"{participant_a['name']} -> {participant_b['name']}")
        print(f"Response will be written to your session. Restart to see it.")
        return

    # Child process - do the actual work
    # Detach from parent
    os.setsid()

    # Close standard file descriptors
    sys.stdin.close()

    # Redirect stdout/stderr to log file
    log_file = LOGS_DIR / "async_chat.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_fd = open(log_file, 'a')
    os.dup2(log_fd.fileno(), sys.stdout.fileno())
    os.dup2(log_fd.fileno(), sys.stderr.fileno())

    print(f"\n[{current_timestamp()}] === Async chat started ===")
    print(f"Initiator: {participant_a['name']} ({session_a})")
    print(f"Responder: {participant_b['name']} ({session_b})")

    # Small delay to ensure parent's tool_result is written
    import time
    time.sleep(2)

    # Now get the LATEST uuid from initiator's session (should be the tool_result)
    parent_uuid_for_response = get_last_uuid(session_file_a)
    print(f"Parent UUID for response: {parent_uuid_for_response}")

    # Step 1: Write message to responder's session
    success, result = write_message_to_session(
        session_file_b,
        participant_a["name"],
        initial_message,
        session_b
    )

    if not success:
        print(f"[ERROR] Failed to write to responder's session: {result}")
        sys.exit(1)

    print(f"[{current_timestamp()}] Wrote message to {participant_b['name']}'s session")

    # Step 2: Trigger responder
    home = participant_b["home"]
    system_home = participant_b.get("system_home", home)

    trigger = f"[CHAT]: Please respond to the message above from {participant_a['name']}."
    cmd = f'cd {home} && HOME={system_home} claude --resume {session_b} -p "{trigger}"'

    print(f"[{current_timestamp()}] Triggering {participant_b['name']}...")

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "HOME": system_home}
        )

        if result.returncode != 0:
            print(f"[ERROR] Trigger failed: {result.stderr}")
            sys.exit(1)

        response = result.stdout.strip()

    except subprocess.TimeoutExpired:
        print(f"[ERROR] Timeout waiting for {participant_b['name']}")
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Exception: {e}")
        sys.exit(1)

    print(f"[{current_timestamp()}] Got response from {participant_b['name']}")
    print(f"Response preview: {response[:200]}...")

    # Step 3: Write response to initiator's session with CORRECT parentUuid
    new_uuid = generate_uuid()
    prompt_id = generate_uuid()

    msg_obj = {
        "parentUuid": parent_uuid_for_response,  # Points to tool_result!
        "isSidechain": False,
        "promptId": prompt_id,
        "type": "user",
        "message": {
            "role": "user",
            "content": f"[{participant_b['name']}]: {response}"
        },
        "uuid": new_uuid,
        "timestamp": current_timestamp(),
        "permissionMode": "default",
        "userType": "external",
        "sessionId": session_a
    }

    with open(session_file_a, 'a') as f:
        f.write(json.dumps(msg_obj, ensure_ascii=False) + '\n')

    print(f"[{current_timestamp()}] Wrote response to {participant_a['name']}'s session")
    print(f"New UUID: {new_uuid}, Parent: {parent_uuid_for_response}")
    print(f"=== Async chat complete ===\n")

    log_fd.close()
    sys.exit(0)


def preflight_check(participant_names: list[str], participants: dict) -> bool:
    """
    Pre-flight checks before conversation.

    Checks:
    - Participant configs exist
    - Home directories exist
    - Session files accessible (if session_id provided)
    """
    all_ok = True

    for name in participant_names:
        print(f"\n=== Checking {name} ===")

        try:
            p = get_participant(name, participants)
        except SystemExit:
            all_ok = False
            continue

        if p.get("type") == "human":
            print(f"  [OK] Human participant (uses CLI interface)")
            continue

        # Check home directory
        home = Path(p["home"])
        if home.exists():
            print(f"  [OK] Home: {home}")
        else:
            print(f"  [FAIL] Home not found: {home}")
            all_ok = False

        # Check system home
        system_home = Path(p.get("system_home", p["home"]))
        claude_dir = system_home / ".claude"
        if claude_dir.exists():
            print(f"  [OK] .claude dir: {claude_dir}")
        else:
            print(f"  [WARN] .claude not found: {claude_dir}")

        # Check settings for Bash(*)
        settings_file = claude_dir / "settings.json"
        if settings_file.exists():
            try:
                with open(settings_file) as f:
                    settings = json.load(f)
                permissions = settings.get("permissions", {}).get("allow", [])
                if "Bash(*)" in permissions:
                    print(f"  [OK] Bash(*) permission configured")
                else:
                    print(f"  [WARN] Bash(*) not in permissions - may need approval")
            except Exception as e:
                print(f"  [WARN] Could not read settings: {e}")

        print(f"  [INFO] Model: {p.get('model', 'unknown')}")

    return all_ok


def main():
    parser = argparse.ArgumentParser(description="Peer Chat - direct two-person conversation")

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # Chat command (new async-style with JSONL writes)
    chat_parser = subparsers.add_parser("chat", help="Start a peer chat (writes to JSONL)")
    chat_parser.add_argument("--from", dest="sender", required=True, help="Initiator name")
    chat_parser.add_argument("--to", dest="recipient", required=True, help="Responder name")
    chat_parser.add_argument("--my-session", required=True, help="Initiator's session ID")
    chat_parser.add_argument("--their-session", required=True, help="Responder's session ID")
    chat_parser.add_argument("--message", "-m", required=True, help="Initial message")
    chat_parser.add_argument("--timeout", type=int, default=180, help="Timeout in seconds")

    # Send message (one-way, response as tool_result)
    send_parser = subparsers.add_parser("send", help="Send a message (one-way)")
    send_parser.add_argument("--from", dest="sender", required=True, help="Sender name")
    send_parser.add_argument("--to", dest="recipient", required=True, help="Recipient name")
    send_parser.add_argument("--session-id", required=True, help="Recipient's session ID")
    send_parser.add_argument("--message", "-m", required=True, help="Message content")
    send_parser.add_argument("--timeout", type=int, default=180, help="Timeout in seconds")

    # Exchange message (bidirectional - old style with bash inject)
    exchange_parser = subparsers.add_parser("exchange", help="Send message and inject response back")
    exchange_parser.add_argument("--from", dest="sender", required=True, help="Sender name")
    exchange_parser.add_argument("--to", dest="recipient", required=True, help="Recipient name")
    exchange_parser.add_argument("--my-session", required=True, help="Sender's session ID")
    exchange_parser.add_argument("--their-session", required=True, help="Recipient's session ID")
    exchange_parser.add_argument("--message", "-m", required=True, help="Message content")
    exchange_parser.add_argument("--timeout", type=int, default=180, help="Timeout in seconds")

    # Pre-flight check
    preflight_parser = subparsers.add_parser("preflight", help="Pre-flight checks")
    preflight_parser.add_argument("participants", nargs="+", help="Participant names to check")

    # List participants
    list_parser = subparsers.add_parser("list", help="List configured participants")

    args = parser.parse_args()

    participants = load_participants()

    if args.command == "list":
        print("Configured participants:")
        for name, config in participants.items():
            ptype = config.get("type", "digital")
            model = config.get("model", "N/A")
            print(f"  {name}: {ptype} ({model})")
        return

    if args.command == "preflight":
        success = preflight_check(args.participants, participants)
        sys.exit(0 if success else 1)

    if args.command == "chat":
        sender = get_participant(args.sender, participants)
        recipient = get_participant(args.recipient, participants)

        start_chat_async(
            participant_a=sender,
            session_a=args.my_session,
            participant_b=recipient,
            session_b=args.their_session,
            initial_message=args.message,
            timeout=args.timeout
        )
        return

    if args.command == "exchange":
        sender = get_participant(args.sender, participants)
        recipient = get_participant(args.recipient, participants)

        success, response = exchange(
            sender=sender,
            sender_session_id=args.my_session,
            recipient=recipient,
            recipient_session_id=args.their_session,
            message=args.message,
            timeout=args.timeout
        )

        # Log the exchange
        log_file = LOGS_DIR / f"{args.sender}_{args.recipient}.jsonl"
        log_message(log_file, args.sender, args.recipient, args.message, success, response)

        if success:
            print(f"\n=== Exchange complete ===")
            print(f"Response from {recipient['name']} injected into your session.")
            print(f"Check your chat to see it as a user message.")
        else:
            print(f"\n[ERROR] {response}", file=sys.stderr)
            sys.exit(1)

        return

    if args.command == "send":
        sender = get_participant(args.sender, participants)
        recipient = get_participant(args.recipient, participants)

        success, response = send_message(
            sender_name=sender["name"],
            recipient=recipient,
            session_id=args.session_id,
            message=args.message,
            timeout=args.timeout
        )

        # Log the message
        log_file = LOGS_DIR / f"{args.sender}_{args.recipient}.jsonl"
        log_message(log_file, args.sender, args.recipient, args.message, success, response)

        if success:
            print(f"\n=== Response from {recipient['name']} ===")
            print(response)
            print("=== End ===")
        else:
            print(f"\n[ERROR] {response}", file=sys.stderr)
            sys.exit(1)

        return

    parser.print_help()


if __name__ == "__main__":
    main()
