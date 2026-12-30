import logging
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from DB.Connection import Connection
from sqlalchemy import create_engine, URL, text

logger = logging.getLogger(__name__)

AR = "؀-ۿ"


class TransPolicyMatchController:
    """
    Extract client_name / client_phone / policy_code from bank-statement
    descriptions.  Pure regex / rules

    client_name now holds BOTH individual and corporate names.

    pipeline rules

    1. Phone + policy code: regex only.
    2. Name, step 1 - TEMPLATE RULES (fixed bank templates).
    3. Name, step 2 - ARABIC FREE-TEXT RULE for hand-typed Arabic remarks.
    4. Name, step 3 - REGEX FALLBACK : for rows the rules
       could not decide, find runs of consecutive "name-like" words
       (same script, no noise words, 2-6 tokens) and score them by
       the context words in front of them (باسم / from / payer name ...).
    """

    # Bank truncates the payer-name field (~23 chars); a lone trailing letter
    # ("... محمد ع") is a cut-off word, not part of the name.
    TRUNCATION_MIN_LEN = 21

    DIGIT_TRANSLATION = str.maketrans(
        "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
        "01234567890123456789",
    )

    # ------------------------------------------------------------------
    # PHONE - a prefix is MANDATORY so bare 10-digit account numbers are
    # not mistaken for phones.
    # ------------------------------------------------------------------
    PHONE_RE = re.compile(r"(?<!\d)(?:0020|\+20|20|0)1[0125]\d{8}(?!\d)")

    # ------------------------------------------------------------------
    # POLICY
    #   26/100/40020/0000360      26-100-40020-0012047
    #   26 100 40020 0028842      25 300 50020 00169
    #   26/100/ 8001/0000851      0029692/40020/100/26   (reversed)
    # ------------------------------------------------------------------
    _SEP = r"(?:\s*[/\-]\s*|\s+)"
    POLICY_RE = re.compile(
        rf"(?<!\d)(\d{{2}}){_SEP}(\d{{3}}){_SEP}(\d{{4,5}}){_SEP}(\d{{4,7}})(?!\d)"
    )
    POLICY_REVERSED_RE = re.compile(
        r"(?<!\d)(\d{4,7})/(\d{4,5})/(\d{3})/(\d{2})(?!\d)"
    )
    # Low-priority: "Policy 78482" / "وثيقه تامين رقم 75306"
    POLICY_SHORT_RE = re.compile(
        rf"(?:policy\s*(?:no\.?|number|#)?\s*:?\s*|وثيق[ةه]\s*(?:تامين|تأمين)?\s*رقم\s*)(\d{{4,8}})",
        re.IGNORECASE,
    )

    NATIONAL_ID_RE = re.compile(r"(?<!\d)[23]\d{13}(?!\d)")

    # ------------------------------------------------------------------
    # Organisation detection (extend freely - this is the main tuning knob)
    # ------------------------------------------------------------------
    ORGANIZATION_WORDS = [
        "company", "compa", "corp", "insurance", "bank", "factory",
        "manufact", "limited", "ltd", "llc", "group", "contract", "touris",
        "invest", "trading", "technolog", "services", "bure", "law firm",
        "for ", "mohandsen", "co.", " co ",
        "constr", "consturc", "dry port", "customers", "credit", "covering",
        "cib client", "between", "national", "madinet", "readymade",
        "مؤسسة", "شركة", "للتصنيع", "لتصنيع", "للتجارة", "للاستيراد",
        "للتصدير", "للبرمجيات", "للتكنولوجيا", "للمقاولات", "لاعمال",
        "للامن", "للخدمات", "للتسويق", "للانشاءات", "وخدمات", "ايتا",
    ]
    ORGANIZATION_TOKENS = {
        "co", "est", "inc", "sae", "cco", "cib",
        "ind", "egypt", "garment", "products", "cargo", "port", "chocol",
        "chocolate", "reg", "num", "automo", "automotive", "inv", "st",
        "street", "contact", "accounts", "account", "customers", "another",
    }

    # Names that must never be returned (our own company / known insurers).
    # Compared in lower case after clean-up.  Extend as needed.
    EXCLUDED_NAMES = {
        "wethaq takaful insurance egypt",
        "orient insurance egypt company",
        "orient insurance egypt",
    }

    # Latin names the bank sometimes splits with a stray space
    # ("AHME D", "MOHAM ED", "E LSAYED"); extend as you meet new ones.
    COMMON_EN_NAMES = {
        "ahmed", "mohamed", "mohammed", "mahmoud", "mostafa", "mustafa",
        "ibrahim", "hassan", "hussein", "saleh", "elsayed", "youssef",
        "yousef", "samy", "sherif", "ahmad", "khaled",
        "elsaid", "mohsen", "salah", "tarek", "amr", "karim", "kareem",
        "moustafa", "hamdy", "gamal", "fathy", "magdy", "essam", "ramy",
        "walid", "waleed", "wael", "nabil", "farid", "fouad", "ayman",
    }
    # A name never ends with one of these -> the word was cut off.
    DANGLING_TAIL = {"el", "al", "abd", "abdel", "abdul", "bin", "ibn",
                     "ال", "عبد", "ابن", "بن"}

    # Words that are descriptive noise in Arabic free-text remarks.
    ARABIC_NOISE = {
        "تحويل", "قيمه", "سداد", "وثيقه", "الوثيقه", "وثيه", "تامين",
        "سياره", "اصدار", "شرقيه", "زوامل", "العميل", "العميله",
        "للعميل", "للعميله", "باسم", "ايداع", "نقدي", "بولايه", "والده",
        "جامبو", "اورينت", "للتامين", "التكافلي", "للتامينالتكافلي",
        "مصر", "مناوله", "رقم", "من", "الي", "الى",
        # extra noise commonly seen in fallback rows
        "قسط", "دفع", "مبلغ", "حساب", "بنك", "فرع", "شيك", "تجديد",
        "عن", "في", "ل", "مع", "تحويلات", "لحظي", "نفقات",
        "معيشه", "مصاريف", "المعيشه", "بناء", "خدمات", "فاتوره",
    }

    # English words that must never be part of a name in the fallback.
    ENGLISH_STOPWORDS = {
        "the", "and", "to", "of", "ref", "trx", "id", "no", "number", "online",
        "mobile", "fund", "funds", "from", "payer", "name", "date", "time",
        "cash", "deposit", "dep", "nonref", "ifo", "bo", "ach", "ipn", "egp",
        "usd", "eur", "fee", "fees", "total", "cheque", "check", "branch",
        "account", "acc", "customer", "beneficiary", "remark", "remarks",
        "living", "expenses", "bill", "bills", "network", "incoming", "inward",
        "outward", "salary", "rent", "loan", "refund", "corporate",
        "supplier", "pmt",
        # added: junk phrases like "between customers' accounts",
        # "Transfer to Another CIB Client"
        "between", "customers", "accounts", "another", "client", "cib",
    }

    # we use this to gave a score to a candidate name based on the context words that appear before it.
    # this is used in the fallback regex when we cannot find a name using the templates or the arabic free text rule.
    NAME_CONTEXT_SCORES = {
        "payer name": 12, "instant transfer from": 10, "fund transfer from": 10,
        "transfer from": 9, "from": 7, "باسم": 10, "للعميلة": 10,
        "للعميل": 10, "العميلة": 8, "العميل": 8, "تأمين سيارة": 5,
        "تامين سياره": 5, "وثيقة": 3,
    }

    ENGLISH_REMARK_NOISE = re.compile(
        r"\b(?:car|cars|insurance|insuranse|inshranc|inshorns|ins|premium|payment|"
        r"pay|policy|medical|invoice|by|for|orient|online|transfer|settlement|"
        r"note|debite|lexus|audi|toyota|fortuner|payment)\b",
        re.IGNORECASE,
    )

    _NOISE_WORDS = ("insurance", "insuranse", "premium", "payment", "policy",
                    "transfer", "online", "invoice", "settlement",
                    "cover", "distribution")

    # words that trail a company name in "Funds B O <COMPANY> <remark>"
    _ORG_TAIL_NOISE = {"insurance", "insuranse", "medical", "health", "payment",
                       "invoice", "inv", "premium", "car", "for", "reg", "num",
                       "no", "ref", "staff", "cost", "costs", "and", "the"}

    # ------------------------------------------------------------------
    # TEMPLATE RULES
    # ------------------------------------------------------------------
    PAYER_END = (
        r"Living\s*Expenses?|نفقات المعيشة|مصاريف المعيشة|Insurance\s*Payment|"
        r"Bill\s*Payments?|BM online|تحويل لحظي|-\s*Total Fees|Invoice|Policy"
    )

    # (kind, regex) - regex group(1) is the raw name.  Tried in order.
    NAME_RULES = [
        ("payer", re.compile(rf"Payer Name:\s*(.+?)(?=\s*(?:{PAYER_END})|$)", re.I)),
        ("plain", re.compile(r"/ORDP/(.+?)/REMI", re.I)),
        ("plain", re.compile(r"Instant Transfer from\s+(.+?),\s*Trx", re.I)),
        ("plain", re.compile(r"IPN network from\s+(.+?)~", re.I)),
        ("plain", re.compile(r"Account to Account Transfer-From-(.+?)\s+To-", re.I)),
        # new: "Fund Transfer from - 105**0028 <NAME> - to - 118*"
        ("plain", re.compile(r"Fund Transfer from\s*-\s*[\d*]+\s+(.+?)\s+-\s+to\b", re.I)),
        # new: "Incoming transfer - SWIFT-<NAME>-<ADDRESS>..."
        ("plain", re.compile(r"Incoming transfer - SWIFT-(.+?)-", re.I)),
        # new: "Incoming ACH transfer- FROM-<NAME>"
        ("plain", re.compile(r"Incoming ACH transfer-\s*FROM-(.+)$", re.I)),
        # new: bank fixed-width field (20 chars) - whitespace was collapsed,
        # so take at most 20 chars (best effort, may be truncated)
        ("plain", re.compile(r"^\S+ \| (?:E-TRF|TRANSF FR)\s+(.{1,20})", re.I)),
        ("plain", re.compile(r"Fund Transfer from\s+([^\d\-*|]+?)\s+-\s", re.I)),
        ("ach", re.compile(r"F\s?RO\s?M\s+(?:EG)?[\d ]{8,}?\s+(.+?)\s*\(", re.I)),
        ("plain", re.compile(r"\bDEP BY\s+(.+?)(?=\s+F/O\b|-?\s*EMPLOYEE\b|\s+DELEGATE\b|$)")),
        ("plain", re.compile(r"NONREF \| FROM\s+(.+?)\s*-")),
        ("plain", re.compile(r"NONREF \|.*\bBY\s+([A-Za-z ]+?)$")),
    ]

    # "... Funds B O <acct> <payer> <remark>"  (payer is right after "B O")
    BENEFICIARY_RE = re.compile(r"\bFunds\s+B\s*O\b\s*:?\s*(?:\d{6,}\s+)?(.*)$", re.I)
    # corporate ACH / S&P:  "<ref> | [1/]<SENDER> TFR+ ..."
    TFR_RE = re.compile(r"^\S+\s*\|\s*(?:\d+/)?(.+?)\s+(?:TFR|S&P)\+")

    SKIP_RE = re.compile(
        r"MER\d{9,}|CHARGE WAIVED|"
        r"^\S+ \| (?:IPN TRANSFER|INC TRANSFER)|EG IPN CR|BM online|"
        r"Transfer between customers|Transfer to Another CIB Client"
    )

    # splits text into candidate words; separators break name runs
    TOKEN_RE = re.compile(r"[^\s/\\|,;:()\-~*@&_#=\[\]{}<>+]+")

    _AR_NOISE_NORM: Optional[set] = None

    # ------------------------------------------------------------------
    def __init__(self, service_desc=None, drop_truncated_tail: bool = False):
        self.service_desc = service_desc
        # True -> a suspected cut-off last word ("... HASSAN GHA") is removed
        # when it cannot be completed from another row.
        self.drop_truncated_tail = drop_truncated_tail
        self.conn = Connection()

    # ------------------------------------------------------------------
    # Normalisation
    # ------------------------------------------------------------------
    @classmethod
    def normalize_text(cls, value: Any) -> str:
        if value is None or pd.isna(value):
            return ""
        text = unicodedata.normalize("NFKC", str(value))
        text = text.translate(cls.DIGIT_TRANSLATION)
        text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def normalize_arabic(text: str) -> str:
        text = text or ""
        text = re.sub(r"[إأآا]", "ا", text)
        text = re.sub(r"ى", "ي", text)
        text = re.sub(r"ة", "ه", text)
        return text

    @classmethod
    def _ar_noise_set(cls) -> set:
        if cls._AR_NOISE_NORM is None:
            cls._AR_NOISE_NORM = {cls.normalize_arabic(n) for n in cls.ARABIC_NOISE}
        return cls._AR_NOISE_NORM

    # ------------------------------------------------------------------
    # Phone
    # ------------------------------------------------------------------
    @classmethod
    def normalize_phone(cls, phone: str) -> Optional[str]:
        phone = re.sub(r"[^\d+]", "", (phone or "").translate(cls.DIGIT_TRANSLATION))
        if phone.startswith("+20"):
            phone = "0" + phone[3:]
        elif phone.startswith("0020"):
            phone = "0" + phone[4:]
        elif phone.startswith("20") and len(phone) == 12:
            phone = "0" + phone[2:]
        return phone if re.fullmatch(r"01[0125]\d{8}", phone) else None

    @classmethod
    def extract_phone(cls, text: str) -> Optional[str]:
        text = cls.normalize_text(text)
        for m in cls.PHONE_RE.finditer(text):
            phone = cls.normalize_phone(m.group(0))
            if phone:
                return phone
        return None

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------
    @classmethod
    def extract_policy_code(cls, text: str) -> Optional[str]:
        """Returns the policy in canonical form YY/BRANCH/LINE/SERIAL."""
        text = cls.normalize_text(text)

        m = cls.POLICY_RE.search(text)
        if m:
            return "/".join(m.groups())

        m = cls.POLICY_REVERSED_RE.search(text)
        if m:
            serial, line, branch, year = m.groups()
            return f"{year}/{branch}/{line}/{serial}"

        m = cls.POLICY_SHORT_RE.search(text)
        if m:
            return m.group(1)
        return None

    # ------------------------------------------------------------------
    # Name helpers
    # ------------------------------------------------------------------
    @classmethod
    def is_organization(cls, name: str) -> bool:
        lowered = f" {name.lower()} "
        if any(w in lowered for w in cls.ORGANIZATION_WORDS):
            return True
        tokens = set(re.findall(r"[a-z]+", lowered))
        return bool(tokens & cls.ORGANIZATION_TOKENS)

    @classmethod
    def clean_name(cls, name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        name = cls.normalize_text(name)

        name = re.sub(r"\bFT\d+[A-Z0-9]*\b", "", name, flags=re.I)
        name = re.sub(r"\bEG\d{10,}\b", "", name, flags=re.I)
        name = cls.PHONE_RE.sub(" ", name)
        name = cls.POLICY_RE.sub(" ", name)
        name = cls.POLICY_REVERSED_RE.sub(" ", name)
        name = re.sub(r"\d+", " ", name)                  # IDs, serials, etc.
        name = re.sub(r"^(?:payer\s*name|customer\s*name|beneficiary\s*name)\s*[:\-]?", "", name, flags=re.I)
        name = re.sub(r"^(?:باسم|العميل|العميلة)\s*[:\-]?\s*", "", name)
        name = re.sub(r"[\s\-_:;,./\\|~*@&()]+", " ", name).strip()

        if not re.search(rf"[A-Za-z{AR}]", name):
            return None
        if name.lower() in {"transfer", "instant transfer", "online transfer",
                            "car insurance", "insurance premium", "living expenses",
                            "تحويل", "تامين", "تأمين", "وثيقة"}:
            return None
        return name

    @classmethod
    def merge_split_words(cls, name: str) -> str:
        """'AHME D FARID' -> 'AHMED FARID',  'E LSAYED' -> 'ELSAYED'."""
        toks = name.split()
        out, i = [], 0
        while i < len(toks):
            if i + 1 < len(toks):
                a, b = toks[i], toks[i + 1]
                joined = (a + b).lower()
                if (min(len(a), len(b)) <= 3 and joined in cls.COMMON_EN_NAMES
                        and not (a.lower() in cls.COMMON_EN_NAMES
                                 and b.lower() in cls.COMMON_EN_NAMES)):
                    out.append(a + b)
                    i += 2
                    continue
            out.append(toks[i])
            i += 1
        return " ".join(out)

    @classmethod
    def strip_truncated_tail(cls, name: str) -> str:
        """'ياسمين هلال حامد محمد ع' -> 'ياسمين هلال حامد محمد'."""
        tokens = name.split()
        if len(tokens) > 2 and len(tokens[-1]) == 1 and len(name) >= cls.TRUNCATION_MIN_LEN:
            tokens = tokens[:-1]
        # trailing "EL"/"AL"/"ال"/"ABD" or a prefix of a remark word ("Insur")
        while len(tokens) > 2 and (
            tokens[-1].lower() in cls.DANGLING_TAIL
            or cls._is_noise_prefix(tokens[-1])
        ):
            tokens = tokens[:-1]
        return " ".join(tokens)

    @classmethod
    def _is_noise_prefix(cls, token: str) -> bool:
        t = token.lower()
        return len(t) >= 4 and any(w.startswith(t) for w in cls._NOISE_WORDS)

    @staticmethod
    def is_valid_name(name: str) -> bool:
        """A name (person or company) needs at least two real words."""
        toks = [t for t in name.split() if len(t) >= 2]
        return len(toks) >= 2

    @classmethod
    def _finish(cls, raw: Optional[str]) -> Optional[str]:
        """clean + truncation fix + reject invalid / excluded names.
        Organisations are ACCEPTED (corporate names are kept)."""
        name = cls.clean_name(raw)
        if not name:
            return None
        name = cls.merge_split_words(name)
        name = cls.strip_truncated_tail(name)

        if not cls.is_valid_name(name):
            return None
        if name.lower() in cls.EXCLUDED_NAMES:
            return None

        return name

    @classmethod
    def _corporate_from_beneficiary(cls, seg: str) -> Optional[str]:
        """'EXEO THERAPEUTICS EGYPT 30 ST ALI AMIN...' -> 'EXEO THERAPEUTICS EGYPT'"""
        head = re.split(r"\bFT\d|\d", seg, maxsplit=1)[0]     # cut at first number / FT ref
        toks = head.split()
        while toks and toks[-1].strip(".,").lower() in cls._ORG_TAIL_NOISE:
            toks.pop()                                         # drop trailing remark words
        head = " ".join(toks)
        if len(toks) >= 2 and cls.is_organization(head):
            return cls._finish(head)
        return None

    @staticmethod
    def _script(token: str) -> str:
        """
        Returns:
            "ar"  Arabic
            "en"  Latin
            "num" digits / symbols
        """
        if re.search(rf"[{AR}]", token):
            return "ar"
        if re.search(r"[A-Za-z]", token):
            return "en"
        return "num"

    def _rule_cash_deposit(self, text: str) -> Optional[str]:
        """
        some client_names are in the middle of a long description, e.g.
        TT123456 - Cash Deposit AHMED MOHAMED HASSAN 29876543210987
        so this method is trying to find cash deposit or home cheque deposit and extract the name after it.
        """
        m = re.search(r"-\s*(?:Cash Deposit|Home Cheque Deposit)\s+(.*)", text)
        if not m:
            return None
        body = m.group(1)

        # national ID is usually right after the name, so we can use it to find the end of the name.
        idm = self.NATIONAL_ID_RE.search(body)
        if idm:
            head = body[:idm.start()]
        else:  # cheque deposits without ID:  "<NAME> - CHEQUE NO ..."
            head = re.split(r"\s+-\s+", body)[0]

        tokens = head.split()
        last_digit = max((i for i, t in enumerate(tokens) if re.search(r"\d", t)), default=-1)
        tokens = tokens[last_digit + 1:]
        if not tokens:
            return None
        run = [tokens[-1]]
        for t in reversed(tokens[:-1]):
            if self._script(t) == self._script(run[0]):
                run.insert(0, t)
            else:
                break
        return " ".join(run)

    def _rule_chfd(self, text: str) -> Optional[str]:
        """
        some client_names are found after CHFD and Cash deposit, e.g.
        NNNCHFD ... Cash deposit | 12345678901234محمد احمد علي - 105
        so we can extract the name after Cash deposit and before the last dash.
        """
        m = re.search(r"Cash deposit\s*\|?\s*(.*)$", text, re.I)
        if not m or "CHFD" not in text:
            return None
        body = m.group(1)
        body = re.sub(r"\s-\s*\d*\s*$", "", body)
        body = body.replace("\\", "/")
        if "مناولة" in body:
            body = body.split("مناولة")[-1]
        body = re.sub(r"[\d\-]{6,}", " ", body)
        return body

    def _rule_cash_depo_ve(self, text: str) -> Optional[str]:
        """
        some client_names are found after Cash Depo VE, e.g.
        12345678901234 Cash Depo VE 12345678901234 محمد احمد علي
        """
        m = re.search(r"Time\s+\d{1,2}:\d{2}:\d{2}\s+(.+)$", text)
        return m.group(1) if m else None

    def _rule_pipe(self, text: str) -> Optional[str]:
        """
        Extracts a client name from pipe-separated | transaction descriptions.

        Supports two formats:
            1. ORIENT | id | id | NA | policy | NAME
            - Searches fields from right to left.
            - Returns the first field containing at least two consecutive
                Arabic or English letters and not matching POLICY_RE.

            2. NAME | policy | ref
            - Checks the first field.
            - Returns it if it contains only Arabic/English letters,
                spaces, periods, apostrophes, or hyphens.

        Returns:
            Optional[str]: The extracted client name, or None if the
            description does not match either supported format.
        """
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 3:
            return None
        first = parts[0]
        if first.upper() == "ORIENT":
            for p in reversed(parts[1:]):
                if re.search(rf"[A-Za-z{AR}]{{2}}", p) and not self.POLICY_RE.search(p):
                    return p
            return None
        if re.fullmatch(rf"[A-Za-z{AR}][A-Za-z{AR} .'\-]+", first):
            return first
        return None

    def _rule_arabic_freetext(self, text: str) -> Optional[str]:
        """
        Hand-typed Arabic remarks, e.g.
            تحويل وثيقه تامين /انتصار على محمد على
            إيداع نقدي سداد وثيه تامين سياره محمد حامد طه عبدالوهاب
        Remove known descriptive words; the longest remaining run is the name.
        """
        if "|" in text or "FT" in text:
            return None
        ar_letters = len(re.findall(rf"[{AR}]", text))
        en_letters = len(re.findall(r"[A-Za-z]", text))
        if ar_letters == 0 or ar_letters < en_letters:
            return None

        t = text.split("بناء على")[0]
        t = self.POLICY_RE.sub(" ", t)
        t = self.POLICY_REVERSED_RE.sub(" ", t)
        t = re.sub(r"\d+", " ", t)
        t = re.sub(r"[A-Za-z]+", " ", t)

        noise = self._ar_noise_set()
        best: list = []
        run: list = []

        def flush():
            nonlocal best, run
            if len(run) > len(best):
                best = run
            run = []

        for chunk in re.split(r"[/\\\-|]+", t):
            for tok in chunk.split():
                tok = tok.strip(".,:;()")
                norm = self.normalize_arabic(tok)
                if len(norm) <= 1 or norm in noise:
                    flush()
                else:
                    run.append(tok)
            flush()

        if 2 <= len(best) <= 6:
            return " ".join(best)
        return None

    def rule_name(self, text: str):
        """
        Returns:
            ("name", value)     a name was read from a known template
            ("skip", None)      template known to carry no client name
            ("fallback", text)  undecided -> run the regex fallback on `text`
        """
        # 1. dedicated templates

        # "... Funds B O <acct> <payer> <remark>"
        m = self.BENEFICIARY_RE.search(text)
        if m:
            seg = m.group(1)
            name = self._corporate_from_beneficiary(seg)       # company first
            if not name:                                       # otherwise an individual
                cands = self.extract_name_candidates(seg)
                name = self._finish(cands[0]["text"]) if cands else None
            if not name:
                # company pays on behalf of a person:
                #   "<COMPANY> FT26110031002825 Ahmed AbdelHamid"
                rm = re.search(r"\bFT\d{8,}\w*\s+(.+)$", seg)
                if rm:
                    cands = self.extract_name_candidates(rm.group(1))
                    name = self._finish(cands[0]["text"]) if cands else None
            return ("name", name) if name else ("skip", None)

        for kind, rx in self.NAME_RULES:
            m = rx.search(text)
            if m:
                name = self._finish(m.group(1))
                if kind == "payer" and name is None:
                    # payer field unusable; the person may be in the remark
                    return "fallback", text[m.end():]
                return ("name", name) if name else ("skip", None)

        for fn in (self._rule_cash_deposit, self._rule_chfd, self._rule_cash_depo_ve):
            raw = fn(text)
            if raw is not None:
                name = self._finish(raw)
                return ("name", name) if name else ("skip", None)

        # 2. corporate ACH (TFR+) / S&P+ : take the sender, person or company
        if "TFR+" in text or "S&P+" in text:
            m = self.TFR_RE.match(text)
            name = self._finish(m.group(1)) if m else None
            return ("name", name) if name else ("skip", None)

        # skip known POS / swift / internal templates
        if self.SKIP_RE.search(text):
            return "skip", None

        # 3. pipe formats
        raw = self._rule_pipe(text)
        if raw:
            name = self._finish(raw)
            if name:
                return "name", name

        # 4. Arabic free-text
        raw = self._rule_arabic_freetext(text)
        if raw:
            name = self._finish(raw)
            if name:
                return "name", name

        # 5. undecided -> regex fallback on a de-noised text
        return "fallback", self.prepare_fallback_text(text)

    # ------------------------------------------------------------------
    # REGEX FALLBACK
    # ------------------------------------------------------------------
    @classmethod
    def prepare_fallback_text(cls, text: str) -> str:
        t = text
        m = re.search(r"Funds B O\s*:?\s*\d*\s*(.*)$", t)           # corporate "Funds I.F.O" rows
        if m:
            t = m.group(1)
        m = re.search(r"Online Transfer\s*-\s*-\s*(.*)$", t)         # free remark
        if m:
            t = cls.ENGLISH_REMARK_NOISE.sub(" ", m.group(1))
        t = re.sub(r"^\S+\s*\|\s*", "", t)                          # bank ref prefix
        t = re.sub(r"\b[A-Z]{2}\d{6,}[A-Z0-9]*\b|\bFT\d+[A-Z0-9]*\b", " ", t)
        t = re.sub(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", " ", t, flags=re.I)
        t = cls.POLICY_RE.sub(" ", t)
        t = cls.POLICY_REVERSED_RE.sub(" ", t)
        t = re.sub(r"\d{5,}", " ", t)
        t = re.sub(rf"(?<=\d)(?=[{AR}])|(?<=[{AR}])(?=\d)", " ", t)
        return re.sub(r"\s+", " ", t).strip()

    @classmethod
    def _classify_token(cls, tok: str) -> Optional[str]:
        """'ar' / 'en' for a usable name word, None for noise or anything else."""
        if re.fullmatch(rf"[{AR}]+", tok):
            if cls.normalize_arabic(tok) in cls._ar_noise_set():
                return None
            return "ar"                      # 1-letter tokens allowed (truncated tail)
        if re.fullmatch(r"[A-Za-z][A-Za-z.'’]*", tok):
            bare = tok.strip(".'’").lower()
            if len(bare) < 2:
                return None
            if bare in cls.ENGLISH_STOPWORDS or cls.ENGLISH_REMARK_NOISE.fullmatch(bare):
                return None
            return "en"
        return None

    @classmethod
    def extract_name_candidates(cls, text: str) -> list:
        """
        Find runs of 2-6 consecutive words of the same script that are not
        noise words.  Returns dicts shaped like the old NER output:
        {"text", "start", "end", "score"}.
        """
        cands: list = []
        run: list = []

        def flush():
            nonlocal run
            if 2 <= len(run) <= 6:
                start, end = run[0][1], run[-1][2]
                cands.append({"text": text[start:end], "start": start,
                              "end": end, "score": 0.5})
            run = []

        prev_end = None
        prev_script = None
        for m in cls.TOKEN_RE.finditer(text):
            tok = m.group(0).strip(".,'’")
            script = cls._classify_token(tok)
            if script is None:
                flush()
                prev_end = prev_script = None
                continue
            if run and (text[prev_end:m.start()].strip() or script != prev_script):
                flush()
            run.append((tok, m.start(), m.end()))
            prev_end, prev_script = m.end(), script
        flush()
        return cands

    @classmethod
    def score_name_candidate(cls, full_text: str, candidate: dict) -> float:
        name = candidate["text"]
        start = candidate["start"]
        base = float(candidate.get("score", 0.0))

        context = full_text[max(0, start - 100):start].lower()
        norm_ctx = cls.normalize_arabic(context)
        context_score = 0
        for marker, sc in cls.NAME_CONTEXT_SCORES.items():
            ml = marker.lower()
            if ml in context or cls.normalize_arabic(ml) in norm_ctx:
                context_score = max(context_score, sc)

        length_bonus = min(len(name.split()), 5) * 1.0         # prefer the complete name
        return base * 10 + context_score + length_bonus

    @classmethod
    def select_best_name(cls, text: str, candidates: list) -> Optional[str]:
        scored = []
        for cand in candidates:
            name = cls._finish(cand.get("text", ""))
            if name:
                scored.append((cls.score_name_candidate(text, cand), name))
        if not scored:
            return None
        scored.sort(key=lambda x: (x[0], len(x[1])), reverse=True)
        return scored[0][1]

    @classmethod
    def regex_fallback_name(cls, text: str) -> Optional[str]:
        return cls.select_best_name(text, cls.extract_name_candidates(text))

    # ------------------------------------------------------------------
    # Cross-row repair of names cut off by the bank (~23 chars)
    # ------------------------------------------------------------------
    @classmethod
    def repair_truncated_names(cls, names: pd.Series, drop_tail: bool = False):
        """
        If 'MOHAMED SEIFELNASR ABDE' appears and the same name with the last
        word complete ('... ABDELHALEM') appears in another row, use the full
        one.  Names in the 21-24 char range that could not be repaired are
        flagged for manual review.
        Returns (repaired_names, suspect_flags).
        """
        full = {n for n in names.dropna().unique()}
        by_len: dict = {}
        for n in full:
            toks = n.split()
            by_len.setdefault(len(toks), []).append((n, toks))

        def fix(n):
            if n is None or pd.isna(n):
                return n, False
            if not 21 <= len(n) <= 24:
                return n, False
            toks = n.split()
            last = cls.normalize_arabic(toks[-1]).lower()
            for cand, ct in by_len.get(len(toks), []):
                if cand == n:
                    continue
                if [cls.normalize_arabic(x).lower() for x in ct[:-1]] != \
                        [cls.normalize_arabic(x).lower() for x in toks[:-1]]:
                    continue
                cl = cls.normalize_arabic(ct[-1]).lower()
                if cl != last and cl.startswith(last):
                    return cand, False
            if drop_tail and len(toks) > 2:
                return " ".join(toks[:-1]), True
            return n, True

        pairs = [fix(n) for n in names]
        return pd.Series([p[0] for p in pairs], index=names.index)

    # ------------------------------------------------------------------
    # Main extraction
    # ------------------------------------------------------------------
    EMPTY = {"client_name": None, "client_phone": None, "policy_code": None}

    def extract_description(self, text: str) -> dict:
        """Single-description convenience wrapper."""
        text = self.normalize_text(text)
        if not text:
            return dict(self.EMPTY)
        status, payload = self.rule_name(text)
        name = None
        if status == "name":
            name = payload
        elif status == "fallback" and payload:
            name = self.regex_fallback_name(payload)
        return {
            "client_name": name,
            "client_phone": self.extract_phone(text),
            "policy_code": self.extract_policy_code(text),
        }

    def process_excel(self, input_path, output_path,
                      description_column: str = "Description") -> pd.DataFrame:




        
        input_path, output_path = Path(input_path), Path(output_path)

        if not input_path.exists():
            
            raise FileNotFoundError(f"Input file does not exist: {input_path}")

        df = pd.read_excel(input_path, dtype=str)
        if description_column not in df.columns:
            raise ValueError(f"Column '{description_column}' not found. Available: {list(df.columns)}")

        norm = df[description_column].fillna("").map(self.normalize_text)
        unique = [t for t in norm.unique().tolist() if t]
        logger.info("Rows: %s | unique descriptions: %s", len(df), len(unique))

        results: dict = {}
        fallback_count = 0
        for desc in unique:
            status, payload = self.rule_name(desc)
            name = None
            if status == "name":
                name = payload
            elif status == "fallback" and payload:
                fallback_count += 1
                name = self.regex_fallback_name(payload)
            results[desc] = {
                "client_name": name,
                "client_phone": self.extract_phone(desc),
                "policy_code": self.extract_policy_code(desc),
            }

        logger.info("Resolved by templates/rules: %s | regex fallback: %s",
                    len(unique) - fallback_count, fallback_count)

        extracted = pd.DataFrame(
            norm.map(lambda d: results.get(d, self.EMPTY)).tolist(), index=df.index
        )
        for col in ("client_name", "client_phone", "policy_code"):
            df[col] = extracted[col]
        df["client_name"] = \
            self.repair_truncated_names(df["client_name"], self.drop_truncated_tail)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_excel(output_path, index=False)
        logger.info("Saved: %s | names=%s phones=%s policies=%s", output_path,
                    df.client_name.notna().sum(), df.client_phone.notna().sum(),
                    df.policy_code.notna().sum())
        return df





    def process_transation_table(self):

        # conn = Connection()

        with self.conn.engine.connect() as connection:
            result = connection.execute(
                text("SELECT DB_NAME()")
            )

            print("Connected database:", result.scalar())

        description_col = self.conn.get_description_col()

        df = pd.DataFrame(description_col)

        norm = df["Description"].fillna("").map(self.normalize_text)

        unique = [t for t in norm.unique().tolist() if t]

        logger.info(
            "Rows: %s | unique descriptions: %s",
            len(df),
            len(unique)
        )

        results: dict = {}
        fallback_count = 0
        for desc in unique:
            status, payload = self.rule_name(desc)
            name = None
            if status == "name":
                name = payload
            elif status == "fallback" and payload:
                fallback_count += 1
                name = self.regex_fallback_name(payload)
            results[desc] = {
                "client_name": name,
                "client_phone": self.extract_phone(desc),
                "policy_code": self.extract_policy_code(desc),
            }

        logger.info("Resolved by templates/rules: %s | regex fallback: %s",
                    len(unique) - fallback_count, fallback_count)

        extracted = pd.DataFrame(
            norm.map(lambda d: results.get(d, self.EMPTY)).tolist(), index=df.index
        )
        for col in ("client_name", "client_phone", "policy_code"):
            df[col] = extracted[col]
        df["client_name"] = \
            self.repair_truncated_names(df["client_name"], self.drop_truncated_tail)

        ## write at table TransactionCollections

        update_query = """
            UPDATE dbo.TransactionCollections
            SET
                Client_name = :client_name,
                Client_phone = :client_phone,
                Policy_code = :policy_code
            WHERE TransactionNo = :TransactionNo
        """

        data = (
            df[[
                "TransactionNo",
                "client_name",
                "client_phone",
                "policy_code"
            ]]
            .astype(object)
            .where(pd.notna(df[[
                "TransactionNo",
                "client_name",
                "client_phone",
                "policy_code"
            ]]), None)
            .to_dict(orient="records")
        )

        rows_updated = self.conn.executemany_update(update_query, data)

        return rows_updated



    @classmethod
    def _policy_key(cls, value) -> Optional[str]:
        """Normalise a policy code so both tables compare in the same format."""
        text = cls.normalize_text(value)
        if not text or text.lower() == "nan":
            return None
        canonical = cls.extract_policy_code(text)       # YY/BRANCH/LINE/SERIAL
        if canonical:
            yy, branch, line, serial = (canonical.split("/") + [None] * 4)[:4] \
                if canonical.count("/") == 3 else (None, None, None, None)
            if yy:
                return f"{yy}/{branch}/{line}/{serial.lstrip('0') or '0'}"
        return re.sub(r"\s+", "", text)




      



    def match_policies(self):
        """
        we have two cases:
        1- if row inside Transaction Table have policy code then use it directly and find it is match with policy code column
        that inside Policies Table

        2- if row inside Transaction Table haven't policy code then use client_name and phone number to find the matching inside
        the join between policies and customers tables

        --> if match found alter the policy code and transaction number to table PolicyTransactionMapping
        """

        trans_df = pd.DataFrame(self.conn.get_all_tran())  # get all data from transaction table
        pol_df = pd.DataFrame(self.conn.get_all_pol()) # get all data from policy table
        total_inserted = 0

        logger.info("tran columns: %s | pol columns: %s",
                    list(trans_df.columns), list(pol_df.columns))

        if trans_df.empty or pol_df.empty:
            logger.info("Nothing to match (transactions=%s, policies=%s)",
                        len(trans_df), len(pol_df))
            return 0

        # keep only the columns we need, with the final names
        trans_df = trans_df[["TransactionNo", "Policy_code"]].rename(
            columns={"Policy_code": "Policy_Code_tran"}
        )
        pol_df = pol_df[["Code"]].rename(columns={"Code": "Policy_Code"})

        trans_df["policy_key"] = trans_df["Policy_Code_tran"].map(self._policy_key)
        pol_df["policy_key"] = pol_df["Policy_Code"].map(self._policy_key)


        missing_policy_code_df = trans_df[trans_df["policy_key"].isna()]

        policy_code_df = trans_df[trans_df["policy_key"].notna()]


        if len(missing_policy_code_df)==0:
            logger.debug("all policy code avaliable")

        if len(policy_code_df)==0:
            logger.warning("No policy code avalaible ")


        # case 1 : get all the rows that have policy code only


        policy_code_df = trans_df[trans_df["policy_key"].notna()]  
        pol_df = (
            pol_df[pol_df["policy_key"].notna()]
            .drop_duplicates(subset="policy_key")
        )

        # inner join using pandas
        # why not make it by sql query?
        # because we want to normalize the policy codes in both tables before matching so we will not be able to use method _policy_key() in query
        matched = policy_code_df.merge(
            pol_df[["policy_key", "Policy_Code"]],
            on="policy_key",
            how="inner",
        )

        logger.debug("Transactions with policy code: %s | matched: %s",
                    len(trans_df), len(matched))

        if matched.empty:
            return 0


        data = (
            matched[["Policy_Code", "TransactionNo"]]
            .drop_duplicates()
            .astype(str)
            .to_dict(orient="records")
        )
        inserted = self.conn.executemany_update(self.conn.insert_query, data)
        total_inserted += inserted or 0



        # case 2: there is no policy code and we have to search with client_name and phone number

        # this query will save the results into table PolicyCustomerMapping
        self.conn.execute_query(self.conn.cst_pol_query)

    
        name_match_query = """
            SELECT
            t.TransactionNo,
            t.Client_name,
            p.Policy_Code
            FROM TransactionCollections as t
            INNER JOIN dbo.PolicyCustomerMapping p
            ON t.Client_name = p.Name;
            
            """

        matched_by_name = pd.DataFrame(self.conn.execute_query(name_match_query))

        if len(matched_by_name)!=0:

            data = (
                matched_by_name[["Policy_Code", "TransactionNo"]]
                .drop_duplicates()
                .astype(str)
                .to_dict(orient="records")
            )

            inserted = self.conn.executemany_update(self.conn.insert_query, data)
            total_inserted += inserted or 0

        else:
            logger.warning("No matching rows with client name")
            


        # phone 

        phone_match_query = """
                        SELECT
                        t.TransactionNo,
                        t.Client_phone,
                        p.Policy_Code
                        FROM TransactionCollections as t
                        INNER JOIN dbo.PolicyCustomerMapping p
                        ON t.Client_phone = p.MobileNumber;
                        
                        """

        matched_by_phone = pd.DataFrame(self.conn.execute_query(phone_match_query))

        if len(matched_by_phone)!=0:
        
            data = (
                matched_by_phone[["Policy_Code", "TransactionNo"]]
                .drop_duplicates()
                .astype(str)
                .to_dict(orient="records")
            )

            inserted = self.conn.executemany_update(self.conn.insert_query, data)
            total_inserted += inserted or 0
        else:
            logger.warning("No matching rows with phone number")



            return total_inserted










        



        


