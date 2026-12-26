"""Reads an address from the customer's own words. Plan step 6.

Plain code, because Legal does not allow addresses to be sent to an AI
provider. The customer confirms the result before it is saved."""
import re

from app.safety import ADDRESS_SIGN, _ascii_digits

PINCODE = re.compile(r"(?:\b(?:pin ?code|pin)\b|पिन\S*|பின்\S*)\D{0,5}([0-9][0-9 ]*[0-9])"
                     r"|(?<![0-9])([1-9][0-9]{2} ?[0-9]{3})(?![0-9])", re.IGNORECASE)
LANDMARK = re.compile(
    r"^(?:landmark|near|opposite|opp|behind|beside|next to)\b[\s:.-]*(?:is |near )?(.+)$"
    r"|^लैंडमार्क\s*:?\s*(.+)$"
    r"|^(.+?)\s+(?:(?:ke|k)\s+(?:paas|pas|samne|saamne|peeche|bagal(?: mein)?)|"
    r"के\s+(?:पास|सामने|पीछे|बगल(?: में)?)|அருகில்|எதிரில்|பக்கத்தில்)(?:\s.*)?$", re.IGNORECASE)
INTRO = re.compile(r"^(?:it is|it's|my address is|(?:the )?(?:full |new |correct )?address(?: is)?|"
                   r"mera (?:address|pata)(?: hai)?|मेरा पता(?: है)?|पता|முகவரி)(?:[\s:-]+|$)", re.IGNORECASE)
NOT_ADDRESS = re.compile(r"^(?:sorry|yes|no|ok|hai|haan|nahi|है|हाँ|नहीं|please|"
                         r".*\b(?:galat|wrong|missing|incomplete)\b.*|.*(?:गलत|தவறு).*)$", re.IGNORECASE)
NO_LANDMARK = re.compile(r"^\W*(?:no|none|nahi|nothing|koi nahi|नहीं|இல்லை)\b", re.IGNORECASE)


def read_address(text, asked=None, has_line1=False):
    """Returns the parts found: line1, landmark, pincode. The pincode may be
    invalid. asked is the part the bot just asked for, if only one."""
    text = _ascii_digits(text)
    found = {}
    match = PINCODE.search(text) or (asked == "pincode" and re.search(r"([0-9][0-9 ]*[0-9])()", text))
    if match:
        found["pincode"] = (match.group(1) or match.group(2)).replace(" ", "")
        text = text[:match.start()] + "," + text[match.end():]

    line1 = []
    for part in re.split(r"[,;\n।]|\.\s|:\s", text):
        part = INTRO.sub("", part.strip(" .-!?")).strip()
        landmark = LANDMARK.match(part)
        if landmark:
            found["landmark"] = next(g for g in landmark.groups() if g).strip(" .:-")
        elif re.fullmatch("[0-9]{4,7}", part) and "pincode" not in found:
            found["pincode"] = part  # wrong length, so the agent will ask again
        elif part and not NOT_ADDRESS.match(part):
            line1.append(part)

    if asked == "landmark" and "landmark" not in found:
        found["landmark"] = "" if NO_LANDMARK.match(text) else ", ".join(line1)
    elif line1 and (not has_line1 or any(ADDRESS_SIGN.search(part) for part in line1)):
        if any(re.search(r"[^\W\d]{3}|[0-9]", part) for part in line1):
            found["line1"] = ", ".join(line1)
    return found
