"""Did the user order this commit or push? Reads their message (and, for a bare "yes", the offer it answers). Stdlib only."""
import json
import os
import re

MACHINE_PROMPT = re.compile(
    r"<agent-message\b|<task-notification\b|\[SYSTEM NOTIFICATION|^Stop hook feedback|"
    r"Another Claude session sent a message", re.I | re.M)


def is_machine_prompt(prompt):
    """Subagent hand-backs, task notifications and hook feedback arrive as 'prompts' but carry no user authority."""
    return bool(MACHINE_PROMPT.search(prompt or ""))


# ---- what the user's message orders. Refusing too much costs one more question; allowing too much costs a push nobody wanted.
_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s"'])+"""
GIT_ACTION = re.compile(
    r"(?<![\w.-])git(?:\.exe)?[\"']?"                                     # git, git.exe, "C:/Program Files/Git/cmd/git.exe"
    rf"(?:\s+(?:-C|-c|--git-dir|--work-tree|--namespace|--exec-path)[\s=]+{_VALUE}|\s+-{{1,2}}[\w-]+(?:={_VALUE})?)*"
    r"\s+(commit|push)(?![\w-])", re.I)
GH_PUSH = re.compile(r"(?<![\w.-])gh(?:\.exe)?[\"']?\s+repo\s+create\b[^;&|\n]*\s--push\b", re.I)
SHELL_TOOLS = ("Bash", "PowerShell")
NEGATION = (r"(?:\b(?:\w+n't|dont|do\s+not|never|not|skip|avoid|stop)\b(?:[\s,]+[\w']+){0,4}?[\s,]+"
            r"|\b(?:no|without)\b(?:\s+[\w']+){0,3}?\s+)")
_DET = (r"(?:the|a|an|my|your|our|his|her|their|its|last|latest|previous|next|first|each|every|per|one|any|some|another|"
        r"initial|web)")
_NOT_AN_ORDER = re.compile(  # "before you push", "I'll push", "how to push"
    r"(?:^|\s)(?:before|after|until|till|when|while|if|whether|on|at|for|from|by|of|with|how|why|what|which|who|i|we|he|she|"
    r"they|you|i'll|we'll|i'd|will|would|should|might|may|did|does)$")
_ASKED_OF_THE_AGENT = re.compile(r"(?:^|\s)(?:can|could|will|would)\s+you$")
_TO = re.compile(r"(?:^|\s)to$")
_TO_ORDER = re.compile(r"\b(?:want|need|like|ask(?:ed)?|you|remember|ahead|free|time|please)\s+to$")
_OBJECT = re.compile(r"(?:it|them|this|these|those|that|everything|all|both|changes|the|my|your|our)\b"
                     r"(?!\s+(?:\w+\s+)?(?:buttons?|notifications?|limits?|deadline|boundaries)\b)")   # "push the button"
_VERB_FOLLOWS = re.compile(  # what comes after the verb, never after the noun ("push notification", "commit message")
    r"(?:$|[-.,!?;:)\"'`&+/]"
    r"|(?:and|then|now|please|pls|with|when|once|after|if|but|as|directly|straight|again|too|also|first|only|for\s+me|main|"
    r"master|origin|upstream|branch|staged|files?|code|work|tags?)\b"
    r"|to\s+(?:\S+\s+){0,3}?\S*(?:main|master|origin|upstream|remote|repo\w*|git\w*|branch|prod\w*|staging|dev\w*)\b"
    r"|\S*[./_\\]\S*)")
_POLITE_QUESTION = re.compile(r"^(?:(?:ok(?:ay)?|yes|great|nice|cool|and|so|now|then|hey|please)\b[\s,]*)*(?:can|could|will|would)\s+you\b")
_AGREES = re.compile(r"^\W*(?:yes|yep|yeah|yup|sure|ok(?:ay)?|go\s+ahead|go\s+for\s+it|do\s+it|please\s+do|approved?|absolutely|"
                     r"definitely|sounds\s+good|lgtm|proceed|confirm(?:ed)?)\b")
_HOLDS = re.compile(r"\b(?:no|not|never|wait|later|but|except|without|hold|stop|only|instead|first|\w+n't|dont)\b|\?")
_OFFER = re.compile(r"\b(?:want\s+me\s+to|shall\s+i|should\s+i|do\s+you\s+want|would\s+you\s+like|may\s+i|can\s+i|ok(?:ay)?\s+to|"
                    r"ready\s+(?:for\s+me\s+)?to|go\s+ahead\s+and)\b")


def _plain(text):
    return (text or "").replace("\u2019", "'").replace("\u2018", "'").lower()


def _is_verb(sentence, start, end):
    """True where commit/push is something to do ("push it"), not a thing ("a push notification", "the last commit")."""
    before = re.sub(r"(?:\s*\b(?:git|please|pls|also|just|kindly))+$", "", sentence[:start].rstrip())
    after = sentence[end:].lstrip()
    has_object = bool(_OBJECT.match(after))
    if re.search(rf"(?:^|\s){_DET}$", before) or (not has_object and re.search(rf"(?:^|\s){_DET}\s+[\w']+$", before)):
        return False
    if _NOT_AN_ORDER.search(before) and not _ASKED_OF_THE_AGENT.search(before):
        return False
    if _TO.search(before) and not _TO_ORDER.search(before):
        return False
    return has_object or bool(_VERB_FOLLOWS.match(after))


def orders(prompt, word):
    """True when the message orders `word` (commit/push). Nouns, negations and questions do not; "can you push it?" does."""
    if is_machine_prompt(prompt):
        return False
    for sentence in re.split(r"(?<=[.!?;\n])\s+|\n|,\s*(?:but|and then)\s+", _plain(prompt)):
        sentence = sentence.strip()
        if sentence.endswith("?") and (not _POLITE_QUESTION.match(sentence) or re.search(r"\bor\b", sentence)):
            continue
        if re.search(NEGATION + rf"{word}\b", sentence):
            continue
        if any(_is_verb(sentence, m.start(), m.end()) for m in re.finditer(rf"(?<![\w-]){word}(?![\w-])", sentence)):
            return True
    return False


def agrees(prompt):
    """A short yes with nothing held back: "yes", "ok, go ahead". "yes, but wait" and "yes?" are not."""
    text = _plain(prompt).strip()
    return not is_machine_prompt(prompt) and len(text.split()) <= 12 and bool(_AGREES.match(text)) and not _HOLDS.search(text)


def offers(reply, word):
    """True when the agent's message ends by offering `word`: "All green. Shall I commit and push it?"."""
    text = _plain(reply).strip()
    asked = list(re.finditer(r"[^.!?\n]*\?", text))
    if not asked or len(text) - asked[-1].end() > 160:
        return False
    question = asked[-1].group(0)
    return bool(_OFFER.search(question) and re.search(rf"(?<![\w-]){word}(?![\w-])", question)
                and not re.search(r"\bor\b", question) and not re.search(NEGATION + rf"{word}\b", question))


def last_reply(transcript):
    """The agent's latest text in this session's transcript, or ''. Only the end of the file is read."""
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 400_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError, ValueError):
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        content = (entry.get("message") or {}).get("content")
        text = content if isinstance(content, str) else "\n".join(
            str(part.get("text") or "") for part in content or [] if isinstance(part, dict) and part.get("type") == "text")
        if text.strip():
            return text
    return ""


def ordered(data):
    """What this message allows: {"commit": bool, "push": bool}. It orders it, or says yes to the agent's offer."""
    prompt = data.get("prompt") or ""
    reply = last_reply(data.get("transcript_path")) if agrees(prompt) else ""
    return {word: orders(prompt, word) or offers(reply, word) for word in ("commit", "push")}


def git_actions(cmd):
    """The guarded git actions in a command line, whatever git is called there."""
    found = {m.lower() for m in GIT_ACTION.findall(cmd or "")}
    return sorted(found | ({"push"} if GH_PUSH.search(cmd or "") else set()))
