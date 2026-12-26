"""Safety: STOP handling, PII masking, no refund or discount promises. Plan step 5.

These are plain code rules, not AI, so they give the same answer every time.

Order for one customer message: is_stop -> mask -> AI. The bot only sends the fixed
texts in texts.py, so the AI cannot promise a customer anything.
"""
import logging
import re
import unicodedata

# Python's \w and \b do not understand Hindi and Tamil vowel signs, so the
# patterns below use \S and spaces for those languages.


def _simplify(text):
    """Lower case, one form per letter, punctuation and emoji become spaces."""
    text = unicodedata.normalize("NFKC", text).lower().replace("\u093c", "")  # Hindi dot
    text = "".join(" " if unicodedata.category(c)[0] in "PS" else c
                   for c in text if unicodedata.category(c) != "Cf")  # Cf: invisible
    return " ".join(text.split())


# ---- 1. STOP ----

STOP_MESSAGES = {
    "stop", "stop it", "unsubscribe", "opt out", "optout", "band karo", "bandh karo",
    "स्टॉप", "बंद करो", "बंद कीजिए", "ஸ்டாப்", "நிறுத்து", "நிறுத்துங்கள்",
}
FILLERS = {"please", "pls", "plz", "ok", "okay", "now", "yes", "haan", "bhai", "bhaiya",
           "ji", "sir", "just", "प्लीज", "भाई"}
STOP_PHRASES = re.compile("|".join([
    r"\b(stop|dont|don t|do not|never) (\S+ )?(messag|msg|text|contact)",
    r"\bstop sending\b",
    r"\bremove my number\b",
    r"\b(message|messages|msg|sms|whatsapp) (\S+ )?(mat|na|band|bandh) (kar|bhej)",
    r"\bbhejna (band|bandh) kar",
    r"(मैसेज|मेसेज|संदेश) (\S+ )?(मत|न|बंद) (कर|भेज)",
    r"(மெசேஜ்|செய்தி)\S* (\S+ )?(அனுப்பாதீர்கள்|அனுப்பாதே|வேண்டாம்)",
]))


def is_stop(text):
    """True if the customer wants no more messages.

    "STOP" must stand alone in its part of the message, because "stop wasting
    my time" is an angry customer, not an opt-out."""
    for part in re.split(r"[,.;!?।\n]+", text):
        words = [word for word in _simplify(part).split() if word not in FILLERS]
        if " ".join(words) in STOP_MESSAGES:
            return True
    return STOP_PHRASES.search(_simplify(text)) is not None


# ---- 2. PII masking ----

PHONE = re.compile(r"(?<![A-Za-z0-9])(?:\+?91[\s-]?|0)?[6-9](?:[\s-]?[0-9]){9}(?![0-9])")
EMAIL_OR_UPI = re.compile(r"[\w.+-]+@[\w.-]+")

# Clear signs of an address.
ADDRESS_SIGN = re.compile("|".join([
    r"(?<![A-Za-z0-9])[1-9][0-9]{2}\s?[0-9]{3}(?![0-9])",  # pincode
    r"\b(?:pin|pincode|pin code)\b\D{0,5}[0-9]+",
    r"(?:पिन|பின்)\S*\D{0,5}[0-9]+",
    r"\b(?:flat|house|h|plot|door|room|shop|lane|gali|street|sector|block|floor|tower|ward)\b"
    r"[\s.]*(?:no|number)?[\s.:#-]*[0-9]+",
    r"(?:फ्लैट|मकान|घर|गली|सेक्टर|प्लॉट)\s*(?:नंबर|नं)?[\s.]*[0-9]+",
    r"(?:வீடு|வீட்டு|கதவு|பிளாட்|தெரு)\s*(?:எண்)?[\s.]*[0-9]+",
    r"\b[0-9]+(?:st|nd|rd|th)\s+(?:cross|main|floor|stage|street|lane|block|phase)\b",
    r"\b[A-Za-z]-[0-9]{1,4}\b",  # B-17
]), re.IGNORECASE)

# Weaker signs, used only right after the bot has asked for an address.
ADDRESS_HINT = re.compile("|".join([
    r"[0-9]",
    r"\b(?:near|opposite|opp|behind|beside|next to|landmark|paas|samne|peeche|bagal|road|nagar|"
    r"colony|apartments?|society|street|mandir|temple|masjid|school|hospital|market|chowk)\b",
    r"पास|सामने|पीछे|बगल|रोड|नगर|कॉलोनी|मंदिर|चौक|அருகில்|எதிரில்|தெரு|நகர்|சாலை|கோவில்",
]), re.IGNORECASE)

TIME_WORD = re.compile("|".join([
    r"\b(?:today|tomorrow|morning|afternoon|evening|aaj|kal|parso|subah|dopahar|shaam|sham)\b",
    r"आज|कल|परसों|सुबह|दोपहर|शाम|இன்று|நாளை|காலை|மதியம்|மாலை",
]), re.IGNORECASE)


def mask(text, ndr=None, vault=None, expecting_address=False):
    """Replace personal data with labels such as [PHONE_1].

    Returns (masked text, vault). The vault maps each label to the real value.
    It stays on our server; pass it back in to keep labels the same for a whole
    conversation. Set expecting_address when the bot has just asked for one."""
    vault = {} if vault is None else vault
    plain = _ascii_digits(text)
    spans = [(m.start(), m.end(), "PHONE") for m in PHONE.finditer(plain)]
    spans += [(m.start(), m.end(), "CONTACT") for m in EMAIL_OR_UPI.finditer(plain)]
    for value, label in _known_values(ndr):
        pattern = rf"(?<!\w){re.escape(value)}(?!\w)"
        spans += [(m.start(), m.end(), label) for m in re.finditer(pattern, plain, re.IGNORECASE)]
    # Look for addresses with phone numbers blanked out, so that part of a
    # phone number is not mistaken for a pincode.
    without_phones = PHONE.sub(lambda m: "x" * len(m.group()), plain)
    spans += [(start, end, "ADDRESS")
              for start, end in _address_spans(without_phones, expecting_address)]

    result, position = [], 0
    # At the same start the longest span wins; spans inside another are skipped.
    for start, end, label in sorted(spans, key=lambda s: (s[0], -s[1])):
        if end <= position:
            continue
        start = max(start, position)
        result += [text[position:start], _label(vault, label, text[start:end])]
        position = end
    return "".join(result) + text[position:], vault


def _ascii_digits(text):
    """Turn Hindi and Tamil digits into 0-9 without changing the length."""
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)


def _known_values(ndr):
    if not ndr:
        return
    name = ndr["customer"]["name"]
    yield name, "NAME"
    for part in name.split():
        if len(part) > 2:
            yield part, "NAME"
    yield ndr["customer"]["phone"], "PHONE"
    yield ndr["address"]["line1"], "ADDRESS"


def _address_spans(text, expecting):
    """An address has no fixed shape, so from the first sign of one, hide the
    rest of the message. Only parts that are purely about time stay visible.
    Hiding too much costs one more question; hiding too little is a leak."""
    first = ADDRESS_SIGN.search(text) or (ADDRESS_HINT.search(text) if expecting else None)
    if not first:
        return []
    ends = [m.end() for m in re.finditer(r"[.!?।:]\s+|\n", text) if m.end() <= first.start()]
    start = ends[-1] if ends else 0
    spans = []
    for part in re.finditer(r"[^\s,;\n][^,;\n]*", text[start:]):
        chunk = part.group().rstrip(" .।!?")
        only_time = (TIME_WORD.search(chunk) and not ADDRESS_SIGN.search(chunk)
                     and not (expecting and ADDRESS_HINT.search(chunk)))
        if not chunk or only_time:
            continue
        begin, end = start + part.start(), start + part.start() + len(chunk)
        if spans and not text[spans[-1][1]:begin].strip(" ,;\n"):
            spans[-1] = (spans[-1][0], end)  # join neighbours into one address
        else:
            spans.append((begin, end))
    return spans


def _label(vault, kind, value):
    for label, known in vault.items():
        if known == value and label.startswith(f"[{kind}_"):
            return label
    count = sum(label.startswith(f"[{kind}_") for label in vault)
    label = f"[{kind}_{count + 1}]"
    vault[label] = value
    return label


# ---- 3. No promises about money ----

PROMISE = re.compile("|".join([
    r"\bdiscount|\brefund|\bcash ?back|\bcoupon|\bvoucher|\bcompensat|\bwaive|\bmoney back\b",
    r"\bfree (of c|deliver|shipping|gift)|\b(for|bilkul) free\b|\bmuft\b",
    r"\b[0-9]+ (off|percent)\b|\b(percent|rupees|rs) off\b",
    r"\bchh?oo?t (de|di|mil)|\bpais[ae] (wapas|vapas|wapis)\b",
    r"छूट(?! ?ग)|डिस्काउंट|रिफंड|कैशबैक|मुफ्त|फ्री|कूपन|पैसे वापस|पैसा वापस",  # not "छूट गई": missed
    r"தள்ளுபடி|இலவச|ரீஃபண்ட்|கேஷ்பேக்|டிஸ்கவுண்ட்|கூப்பன்|பணத்தை? திரும்ப|பணம் திரும்ப",
]))

SAFE_REPLY = {
    "en": "I can't promise a discount or refund. I can arrange another delivery, "
          "or send the parcel back. Which would you like?",
    "hinglish": "Main discount ya refund ka vaada nahi kar sakta. Delivery dobara bhej sakta hoon, "
                "ya parcel wapas kar sakta hoon. Aap kya chahenge?",
    "hi": "मैं छूट या रिफंड का वादा नहीं कर सकता। मैं डिलीवरी दोबारा भेज सकता हूँ "
          "या पार्सल वापस कर सकता हूँ। आप क्या चाहेंगे?",
    "ta": "தள்ளுபடி அல்லது பணம் திரும்பத் தருவதாக என்னால் உறுதியளிக்க முடியாது. மீண்டும் டெலிவரி "
          "செய்யலாம் அல்லது பார்சலைத் திருப்பி அனுப்பலாம். எது வேண்டும்?",
}


def mentions_money_offer(text):
    return PROMISE.search(_simplify(text)) is not None


# ---- 4. Logs ----

class MaskingFormatter(logging.Formatter):
    """Masks the finished log line, including error tracebacks."""

    def __init__(self, inner):
        super().__init__()
        self.inner = inner

    def format(self, record):
        return "\n".join(mask(line)[0] for line in self.inner.format(record).split("\n"))


def protect_logs():
    """Mask everything written by our app and by the web server."""
    logging.basicConfig(level=logging.INFO)
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not isinstance(handler.formatter, MaskingFormatter):
                handler.setFormatter(MaskingFormatter(handler.formatter or logging.Formatter()))
