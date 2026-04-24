#!/usr/bin/env python3
"""
Peer Chat - Two-person direct conversation
MVP for Constellation Chat system

Usage:
  python3 peer_chat.py --from vesper --to perplexity --session-id <id> --message "Hello!"
  python3 peer_chat.py --preflight vesper perplexity  # Check both participants ready
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
import yaml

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


def current_timestamp() -> str:
    """Generate ISO timestamp."""
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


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

    # Send message
    send_parser = subparsers.add_parser("send", help="Send a message")
    send_parser.add_argument("--from", dest="sender", required=True, help="Sender name")
    send_parser.add_argument("--to", dest="recipient", required=True, help="Recipient name")
    send_parser.add_argument("--session-id", required=True, help="Recipient's session ID")
    send_parser.add_argument("--message", "-m", required=True, help="Message content")
    send_parser.add_argument("--timeout", type=int, default=180, help="Timeout in seconds")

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
