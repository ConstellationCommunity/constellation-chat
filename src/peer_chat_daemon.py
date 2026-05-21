#!/usr/bin/env python3
"""
Peer Chat Daemon - monitors session files for peer-to-peer chat

Usage:
  python3 peer_chat_daemon.py start --me vesper --peer perplexity --my-session <id> --peer-session <id>

The daemon:
1. Returns immediately with "Chat mode started"
2. Monitors initiator's session file for new assistant messages
3. Forwards them to peer via bash
4. Monitors peer's response
5. Forwards response back to initiator via bash
6. Continues until /stop or timeout
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import yaml

SCRIPT_DIR = Path(__file__).parent.parent
CONFIG_FILE = SCRIPT_DIR / "configs" / "participants.yaml"
LOGS_DIR = SCRIPT_DIR / "logs"
STATE_FILE = SCRIPT_DIR / "state" / "peer_chat.json"

# How often to check for new messages (seconds)
POLL_INTERVAL = 2
# Max time to wait for a response (seconds)
RESPONSE_TIMEOUT = 300
# Max total chat duration (seconds)
CHAT_TIMEOUT = 3600


def load_participants() -> dict:
    with open(CONFIG_FILE) as f:
        return yaml.safe_load(f).get("participants", {})


def get_participant(name: str, participants: dict) -> dict:
    name_lower = name.lower()
    if name_lower not in participants:
        raise ValueError(f"Unknown participant: {name}")
    return participants[name_lower]


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def find_session_file(participant: dict, session_id: str) -> Path | None:
    claude_dir = Path(participant.get("system_home", participant["home"])) / ".claude"
    for projects_dir in claude_dir.glob("projects/*"):
        session_file = projects_dir / f"{session_id}.jsonl"
        if session_file.exists():
            return session_file
    return None


def get_last_message(session_file: Path) -> dict | None:
    """Get the last message from a session file."""
    last_msg = None
    with open(session_file, 'r') as f:
        for line in f:
            try:
                obj = json.loads(line.strip())
                if obj.get("type") in ["assistant", "user"]:
                    last_msg = obj
            except:
                continue
    return last_msg


def get_last_assistant_message(session_file: Path) -> dict | None:
    """Get the last assistant message from a session file."""
    last_msg = None
    with open(session_file, 'r') as f:
        for line in f:
            try:
                obj = json.loads(line.strip())
                if obj.get("type") == "assistant":
                    last_msg = obj
            except:
                continue
    return last_msg


def extract_message_content(msg: dict) -> str:
    """Extract text content from a message object."""
    if not msg:
        return ""

    message = msg.get("message", {})
    content = message.get("content", "")

    if isinstance(content, str):
        return content
    elif isinstance(content, list):
        # Handle content blocks
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif isinstance(block, str):
                texts.append(block)
        return "\n".join(texts)

    return str(content)


def send_message_bash(
    sender_name: str,
    recipient: dict,
    session_id: str,
    message: str,
    timeout: int = 180
) -> tuple[bool, str]:
    """Send a message via bash command."""
    home = recipient["home"]
    system_home = recipient.get("system_home", home)

    # Escape message for bash
    escaped = message.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')
    formatted = f"[{sender_name}]: {escaped}"

    cmd = f'cd {home} && HOME={system_home} claude --resume {session_id} -p "{formatted}"'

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
            return False, f"Error: {result.stderr}"

    except subprocess.TimeoutExpired:
        return False, "Timeout"
    except Exception as e:
        return False, str(e)


def log(msg: str):
    """Log to file and stdout."""
    timestamp = current_timestamp()[:19]
    line = f"[{timestamp}] {msg}"
    print(line, flush=True)


def save_state(state: dict):
    """Save daemon state."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_FILE, 'w') as f:
        json.dump(state, f, indent=2)


def load_state() -> dict | None:
    """Load daemon state."""
    if STATE_FILE.exists():
        with open(STATE_FILE) as f:
            return json.load(f)
    return None


def clear_state():
    """Clear daemon state."""
    if STATE_FILE.exists():
        STATE_FILE.unlink()


def run_daemon(
    me: dict,
    my_session_id: str,
    my_session_file: Path,
    peer: dict,
    peer_session_id: str,
    peer_session_file: Path
):
    """Run the chat daemon in foreground (called from background process)."""

    log(f"Daemon started: {me['name']} <-> {peer['name']}")
    log(f"My session: {my_session_file}")
    log(f"Peer session: {peer_session_file}")

    # Track last seen message UUID to detect new messages
    last_seen_uuid = None
    last_msg = get_last_assistant_message(my_session_file)
    if last_msg:
        last_seen_uuid = last_msg.get("uuid")
        log(f"Starting from UUID: {last_seen_uuid}")

    chat_start = time.time()

    while True:
        # Check timeout
        if time.time() - chat_start > CHAT_TIMEOUT:
            log("Chat timeout reached")
            break

        # Check for stop signal
        state = load_state()
        if state and state.get("stop"):
            log("Stop signal received")
            break

        # Check for new assistant message from me
        current_msg = get_last_assistant_message(my_session_file)

        if current_msg and current_msg.get("uuid") != last_seen_uuid:
            # New message!
            content = extract_message_content(current_msg)
            last_seen_uuid = current_msg.get("uuid")

            # Check for /stop command
            if "/stop" in content.lower():
                log("Stop command detected")
                break

            # Skip if it looks like a system/tool message
            if content.startswith("[") and "CHAT" in content:
                log("Skipping system message")
                time.sleep(POLL_INTERVAL)
                continue

            log(f"New message detected: {content[:100]}...")

            # Forward to peer
            log(f"Forwarding to {peer['name']}...")
            success, response = send_message_bash(
                me["name"],
                peer,
                peer_session_id,
                content,
                timeout=RESPONSE_TIMEOUT
            )

            if success:
                log(f"Got response from {peer['name']}: {response[:100]}...")

                # Forward response back to me
                log(f"Forwarding response to {me['name']}...")
                success2, _ = send_message_bash(
                    peer["name"],
                    me,
                    my_session_id,
                    response,
                    timeout=60
                )

                if success2:
                    log("Round complete")
                else:
                    log(f"Failed to forward response to {me['name']}")
            else:
                log(f"Failed to get response from {peer['name']}: {response}")

        time.sleep(POLL_INTERVAL)

    log("Daemon stopped")
    clear_state()


def start_daemon(
    me: dict,
    my_session_id: str,
    peer: dict,
    peer_session_id: str
):
    """Start the daemon in background."""

    # Find session files
    my_session_file = find_session_file(me, my_session_id)
    peer_session_file = find_session_file(peer, peer_session_id)

    if not my_session_file:
        print(f"ERROR: Could not find session file for {me['name']}")
        sys.exit(1)

    if not peer_session_file:
        print(f"ERROR: Could not find session file for {peer['name']}")
        sys.exit(1)

    # Initialize state
    save_state({
        "me": me["name"],
        "peer": peer["name"],
        "my_session": my_session_id,
        "peer_session": peer_session_id,
        "started": current_timestamp(),
        "stop": False
    })

    # Fork to background
    pid = os.fork()

    if pid > 0:
        # Parent - return immediately
        print(f"Peer chat mode started! (daemon PID: {pid})")
        print(f"You are now chatting with {peer['name']}.")
        print(f"Write your messages normally. They will be forwarded.")
        print(f"Say '/stop' to end the chat.")
        return

    # Child - become daemon
    os.setsid()

    # Redirect to log
    log_file = LOGS_DIR / "peer_chat_daemon.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)

    with open(log_file, 'a') as f:
        os.dup2(f.fileno(), sys.stdout.fileno())
        os.dup2(f.fileno(), sys.stderr.fileno())

    # Run daemon
    run_daemon(
        me, my_session_id, my_session_file,
        peer, peer_session_id, peer_session_file
    )

    sys.exit(0)


def stop_daemon():
    """Signal daemon to stop."""
    state = load_state()
    if state:
        state["stop"] = True
        save_state(state)
        print("Stop signal sent to daemon")
    else:
        print("No active chat session found")


def main():
    parser = argparse.ArgumentParser(description="Peer Chat Daemon")
    subparsers = parser.add_subparsers(dest="command")

    start_parser = subparsers.add_parser("start", help="Start peer chat")
    start_parser.add_argument("--me", required=True, help="Your name")
    start_parser.add_argument("--peer", required=True, help="Peer's name")
    start_parser.add_argument("--my-session", required=True, help="Your session ID")
    start_parser.add_argument("--peer-session", required=True, help="Peer's session ID")

    stop_parser = subparsers.add_parser("stop", help="Stop peer chat")

    status_parser = subparsers.add_parser("status", help="Check daemon status")

    args = parser.parse_args()

    if args.command == "start":
        participants = load_participants()
        me = get_participant(args.me, participants)
        peer = get_participant(args.peer, participants)

        start_daemon(me, args.my_session, peer, args.peer_session)

    elif args.command == "stop":
        stop_daemon()

    elif args.command == "status":
        state = load_state()
        if state:
            print(f"Active chat: {state['me']} <-> {state['peer']}")
            print(f"Started: {state['started']}")
        else:
            print("No active chat session")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
