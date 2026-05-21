#!/usr/bin/env python3
"""
Group Chat Runner - orchestrated multi-participant chat with Ruth as conductor

Usage:
  python3 group_chat_runner.py --participants <file.yaml> [--session <name>]

Flow:
1. Ruth writes message, presses Enter
2. Script suggests next participant number
3. Ruth presses Enter (accept) or types different number
4. Script sends accumulated messages to that participant
5. Participant responds, script logs and displays
6. Repeat until /stop
"""

import argparse
import json
import os
import re
import subprocess
import sys
import readline  # for input history
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import yaml

SCRIPT_DIR = Path(__file__).parent.parent
LOGS_DIR = SCRIPT_DIR / "logs"
STATE_DIR = SCRIPT_DIR / "state"
ENVIRONMENTS_DIR = Path(__file__).parent / "environments"

def current_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def current_timestamp_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


class Participant:
    def __init__(self, number: int, name: str, session_id: str, env_type: str, config: dict):
        self.number = number
        self.name = name
        self.session_id = session_id
        self.env_type = env_type  # 'cc', 'codex', 'terminal'
        self.config = config  # home, system_home, etc.
        self.last_seen_index = -1  # index of last message they saw

    def __repr__(self):
        return f"Participant({self.number}: {self.name} [{self.env_type}])"


class Message:
    def __init__(self, sender: str, content: str, timestamp: str = None):
        self.sender = sender
        self.content = content
        self.timestamp = timestamp or current_timestamp()

    def format_for_log(self) -> str:
        return f"[{self.sender}] {self.timestamp}\n{self.content}\n"

    def format_for_send(self) -> str:
        return f"[{self.sender}]: {self.content}"


class GroupChatRunner:
    def __init__(self, participants_file: str, session_name: str = None):
        self.participants: list[Participant] = []
        self.messages: list[Message] = []
        self.current_round = 0
        self.session_name = session_name or f"group_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        self.log_file = LOGS_DIR / f"{self.session_name}.md"
        self.state_file = STATE_DIR / "group_chat.json"
        self.running = True

        self._load_participants(participants_file)
        self._init_log()

    def _load_participants(self, filepath: str):
        """Load participants from YAML file."""
        with open(filepath) as f:
            data = yaml.safe_load(f)

        # Load base participant configs
        base_configs = {}
        config_file = SCRIPT_DIR / "configs" / "participants.yaml"
        if config_file.exists():
            with open(config_file) as f:
                base_configs = yaml.safe_load(f).get("participants", {})

        # Parse participant list
        for item in data.get("group_chat", []):
            number = item["number"]
            name = item["name"]
            session_id = item.get("session_id", "")
            env_type = item.get("env", "cc")

            # Get base config for this participant
            config = base_configs.get(name.lower(), {})
            config.update(item.get("config", {}))

            participant = Participant(number, name, session_id, env_type, config)
            self.participants.append(participant)

        self.participants.sort(key=lambda p: p.number)
        print(f"Loaded {len(self.participants)} participants:")
        for p in self.participants:
            print(f"  {p.number}: {p.name} [{p.env_type}]")
        print()

    def _init_log(self):
        """Initialize log file."""
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        STATE_DIR.mkdir(parents=True, exist_ok=True)

        with open(self.log_file, 'w') as f:
            f.write(f"# Group Chat: {self.session_name}\n")
            f.write(f"Started: {current_timestamp()}\n\n")
            f.write("## Participants\n")
            for p in self.participants:
                f.write(f"- {p.number}: {p.name} [{p.env_type}]\n")
            f.write("\n---\n\n")

    def _append_to_log(self, message: Message):
        """Append message to log file."""
        with open(self.log_file, 'a') as f:
            f.write(message.format_for_log())
            f.write("\n")

    def _save_state(self):
        """Save current state."""
        state = {
            "session_name": self.session_name,
            "current_round": self.current_round,
            "messages": [
                {"sender": m.sender, "content": m.content, "timestamp": m.timestamp}
                for m in self.messages
            ],
            "participants": [
                {"number": p.number, "name": p.name, "last_seen_index": p.last_seen_index}
                for p in self.participants
            ]
        }
        with open(self.state_file, 'w') as f:
            json.dump(state, f, indent=2)

    def _get_messages_for_participant(self, participant: Participant) -> list[Message]:
        """Get all messages since participant's last turn."""
        return self.messages[participant.last_seen_index + 1:]

    def _find_session_file(self, participant: Participant) -> Optional[Path]:
        """Find session file for CC participant."""
        if not participant.session_id:
            return None

        home = participant.config.get("system_home", participant.config.get("home", ""))
        if not home:
            return None

        claude_dir = Path(home) / ".claude"
        for projects_dir in claude_dir.glob("projects/*"):
            session_file = projects_dir / f"{participant.session_id}.jsonl"
            if session_file.exists():
                return session_file
        return None

    def _insert_messages_as_lines(self, session_file: Path, messages: list[Message]) -> bool:
        """Insert messages as user-message lines into session file."""
        if not messages:
            return True

        try:
            # Find last line that has uuid (skip service lines like permission-mode)
            # Read from end for efficiency
            with open(session_file, 'r') as f:
                lines = f.readlines()

            last_obj = None
            session_id = None
            for line in reversed(lines):
                if line.strip():
                    try:
                        obj = json.loads(line)
                        if obj.get("uuid") and not last_obj:
                            last_obj = obj
                        if obj.get("sessionId") and not session_id:
                            session_id = obj.get("sessionId")
                        if last_obj and session_id:
                            break
                    except:
                        continue

            if not last_obj:
                return False

            parent_uuid = last_obj.get("uuid")

            # Generate new messages
            import uuid as uuid_module
            import random
            import string

            new_lines = []
            for msg in messages:
                new_uuid = str(uuid_module.uuid4())
                prompt_id = str(uuid_module.uuid4())
                msg_id = "msg_" + ''.join(random.choices(string.ascii_letters + string.digits, k=24))

                user_msg = {
                    "parentUuid": parent_uuid,
                    "isSidechain": False,
                    "promptId": prompt_id,
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": msg.format_for_send()
                    },
                    "uuid": new_uuid,
                    "timestamp": current_timestamp_iso(),
                    "sessionId": session_id,
                    "version": "2.1.118"
                }
                new_lines.append(json.dumps(user_msg, ensure_ascii=False))
                parent_uuid = new_uuid

            # Append to file
            with open(session_file, 'a') as f:
                for line in new_lines:
                    f.write(line + '\n')

            return True

        except Exception as e:
            print(f"Error inserting messages: {e}")
            return False

    def _send_message_cc(self, participant: Participant, message: str, timeout: int = 300) -> tuple[bool, str]:
        """Send message via Claude Code."""
        home = participant.config.get("home", "")
        system_home = participant.config.get("system_home", home)

        if not home or not participant.session_id:
            return False, "Missing home or session_id"

        # Escape for bash
        escaped = message.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')

        cmd = f'cd {home} && HOME={system_home} claude --resume {participant.session_id} -p "{escaped}"'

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

    def _send_to_participant(self, participant: Participant) -> Optional[str]:
        """Send accumulated messages to participant, return their response."""
        messages_to_send = self._get_messages_for_participant(participant)

        if not messages_to_send:
            print(f"No new messages for {participant.name}")
            return None

        if participant.env_type == "terminal":
            # Display messages for Ruth to copy
            print(f"\n{'='*60}")
            print(f"Messages for {participant.name} (copy to their chat):")
            print('='*60)
            for msg in messages_to_send:
                print(msg.format_for_send())
                print()
            print('='*60)

            # Wait for Ruth to paste their response
            print(f"\nEnter {participant.name}'s response (end with empty line):")
            lines = []
            while True:
                try:
                    line = input()
                    if line == "":
                        break
                    lines.append(line)
                except EOFError:
                    break

            response = "\n".join(lines)
            return response if response else None

        elif participant.env_type == "cc":
            # Claude Code: insert all but last as lines, send last
            session_file = self._find_session_file(participant)

            if len(messages_to_send) > 1 and session_file:
                # Insert all but last
                if not self._insert_messages_as_lines(session_file, messages_to_send[:-1]):
                    print(f"Warning: failed to insert messages as lines")

            # Send last message
            last_msg = messages_to_send[-1]
            print(f"Sending to {participant.name}...")

            success, response = self._send_message_cc(participant, last_msg.format_for_send())

            if success:
                return response
            else:
                print(f"Error sending to {participant.name}: {response}")
                return None

        elif participant.env_type == "codex":
            # Codex: simpler, just format and send all messages
            # (implement when needed)
            print(f"Codex environment not yet implemented")
            return None

        return None

    def _get_next_participant(self, current: int) -> int:
        """Get next participant number in round-robin."""
        numbers = [p.number for p in self.participants]
        try:
            idx = numbers.index(current)
            next_idx = (idx + 1) % len(numbers)
            return numbers[next_idx]
        except ValueError:
            return numbers[0] if numbers else 0

    def run(self):
        """Main loop."""
        print(f"\nGroup Chat Started: {self.session_name}")
        print("Commands: /stop to end, /status for state, /log to show log path")
        print("="*60)

        current_participant_idx = 0

        while self.running:
            current = self.participants[current_participant_idx]

            if current.env_type == "terminal" and current.number == 0:
                # Ruth's turn - write a message
                print(f"\n[{current.name}] Your message (or command):")
                try:
                    user_input = input("> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nExiting...")
                    self.running = False
                    break

                if not user_input:
                    continue

                # Check for commands
                if user_input.lower() == "/stop":
                    print("Stopping group chat...")
                    self.running = False
                    break
                elif user_input.lower() == "/status":
                    print(f"Round: {self.current_round}, Messages: {len(self.messages)}")
                    for p in self.participants:
                        print(f"  {p.number}: {p.name} - last seen: {p.last_seen_index}")
                    continue
                elif user_input.lower() == "/log":
                    print(f"Log file: {self.log_file}")
                    continue

                # Create message
                msg = Message(current.name, user_input)
                self.messages.append(msg)
                self._append_to_log(msg)
                current.last_seen_index = len(self.messages) - 1
                self._save_state()

            else:
                # Send to this participant
                response = self._send_to_participant(current)

                if response:
                    # Check for /stop in response
                    if "/stop" in response.lower():
                        print(f"{current.name} requested stop")
                        self.running = False
                        break

                    # Create message from response
                    msg = Message(current.name, response)
                    self.messages.append(msg)
                    self._append_to_log(msg)
                    current.last_seen_index = len(self.messages) - 1
                    self._save_state()

                    # Display response
                    print(f"\n[{current.name}]:")
                    print(response[:500] + "..." if len(response) > 500 else response)

            # Suggest next participant
            next_num = self._get_next_participant(current.number)
            print(f"\nNext: {next_num} ", end="")

            try:
                choice = input("(Enter or number): ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nExiting...")
                self.running = False
                break

            if choice == "":
                # Accept suggestion
                target_num = next_num
            elif choice.isdigit():
                target_num = int(choice)
            elif choice.lower() == "/stop":
                self.running = False
                break
            else:
                print(f"Invalid input: {choice}")
                continue

            # Find participant by number
            found = False
            for i, p in enumerate(self.participants):
                if p.number == target_num:
                    current_participant_idx = i
                    found = True
                    break

            if not found:
                print(f"Participant {target_num} not found")

            # Check if we completed a round
            if target_num == 0:
                self.current_round += 1
                print(f"\n--- Round {self.current_round} ---")

        # Cleanup
        print(f"\nChat ended. Log saved to: {self.log_file}")
        self._save_state()


def main():
    parser = argparse.ArgumentParser(description="Group Chat Runner")
    parser.add_argument("--participants", "-p", required=True, help="Participants YAML file")
    parser.add_argument("--session", "-s", help="Session name (default: auto-generated)")

    args = parser.parse_args()

    if not Path(args.participants).exists():
        print(f"Error: participants file not found: {args.participants}")
        sys.exit(1)

    runner = GroupChatRunner(args.participants, args.session)
    runner.run()


if __name__ == "__main__":
    main()
