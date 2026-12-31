#!/usr/bin/env python3
"""Extract payment provenance from receipt OCR.

The OCR layer identifies payment method and card last-four only. Ownership/payer
resolution belongs in the database-backed payment-card lookup module.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Optional


def item_section_text(text: str) -> str:
    """Keep purchase rows before an explicitly labelled card transaction block.

    OCR crops may omit a merchant header. This boundary therefore applies to
    each independent reading, including readings containing only payment data.
    The original text remains available for payment/tax/date extraction.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        record = re.fullmatch(r'[-_\s]*transaction\s+record[-_\s]*',line,re.I)
        purchase = re.fullmatch(r'\s*type\s*[:;]\s*purchase(?:\s+amount)?\s*',line,re.I)
        account = any(re.match(r'\s*acct\s*[:;]\s*(?:visa|master\s*card|amex|interac|debit|gift\s*card|cash)\b',
                               following,re.I) for following in lines[i+1:i+4])
        if record or (purchase and account):
            return '\n'.join(lines[:i])
    return text


@dataclass(frozen=True)
class PaymentProvenance:
    payment_method: Optional[str] = None
    card_last4: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


CARD_METHOD_PATTERNS = (
    (re.compile(r'^\s*CARD\s+(?:TYPE\s*[:;]?\s*)?MC\b',re.I), 'Mastercard'),
    (re.compile(r"\bmaster\s*card\b|\bmastercard\b", re.I), "Mastercard"),
    (re.compile(r"\bvisa\b", re.I), "Visa"),
    (re.compile(r"\bamex\b|american\s+express", re.I), "Amex"),
    (re.compile(r"\binterac\b|\bdebit\b", re.I), "Debit"),
)

MASKED_LAST4_PATTERNS = (
    re.compile(r'\bdirect\s+payment\s*[*xXKk#\s-]{4,}?(\d{4})\b', re.I),
    re.compile(r"\b(?:visa|master\s*card|mastercard|amex)(?:\s+credit(?:\s+card)?)?\s+(?:#|(?:card\s+)?(?:number|no\.?))\s*[:;]?\s*[*xX#-][*xX#\s-]{3,}(\d{4})\b", re.I),
    re.compile(r"\b(?:visa|master\s*card|mastercard|amex)(?:\s+credit(?:\s+card)?)?\s*[*xX#-][*xX#\s-]*(\d{4})\b", re.I),
    re.compile(r"\bcard\s+number\s*[:;]\s*[*xXKk#«»*\s-]+?(\d{4})\b", re.I),
    re.compile(r"\b(?:account|acct)\s*(?:number|#)?\s*[:;#-]?\s*[*xXKk#«»*\s-]+?(\d{4})\b", re.I),
)

PAYMENT_EVIDENCE_RE = re.compile(
    r"(?:\bacct\s*:|\bcard\s+type\s*:|\bcard\s+number\s*[:;]|\btender\b|"
    r"\btrans\s+type\s*:\s*purchase|\bvisa(?:\s+credit(?:\s+card)?)?\b|"
    r"\bmaster\s*card\b|\bmastercard\b|\binterac\b|\bdebit\b|\bamex\b)",
    re.I,
)

CASH_TENDER_RE = re.compile(r"^\s*(?:cash\s+(?:tender|payment)|tender\s+cash)\b", re.I)
BRACKETED_CARD_RE = re.compile(
    r"\s*\[(?:visa|master\s*card|amex|american\s+express)\s+(\d{4})\]\s*", re.I,
)


def normalize_payment_method(text: str) -> Optional[str]:
    for pattern, method in CARD_METHOD_PATTERNS:
        if pattern.search(text):
            return method
    if CASH_TENDER_RE.search(text):
        return "Cash"
    return None


def card_last4_evidence(text: str) -> list[dict]:
    """Retain masked tails with bounded terminal context and source line numbers."""
    lines = text.splitlines()
    readings = []
    for index, line in enumerate(lines):
        # Electronic receipts can print only the brand and last four inside
        # brackets. Require the entire token, never truncate an unmasked PAN
        # or interpret a bare brand followed by a price/year as card evidence.
        bracketed = BRACKETED_CARD_RE.fullmatch(line)
        if bracketed:
            readings.append({'value': bracketed[1], 'line_numbers': [index + 1]})
        for pattern in MASKED_LAST4_PATTERNS:
            match = pattern.search(line)
            if match:
                readings.append({'value': match.group(1), 'line_numbers': [index + 1]})
        interac_mask=re.fullmatch(r'\s*[*xXKk#-][*xXKk#\s-]{3,}(\d{4})(?:\s+P)?\s*',line,re.I)
        if interac_mask:
            prior=index-1
            if prior>=0 and re.fullmatch(r'\s*from\s+(?:default|chequing|checking|savings|current)\s*',lines[prior],re.I):
                prior-=1
            if prior>=0 and re.fullmatch(r'\s*(?:interac|debit)\s+purchase\s*',lines[prior],re.I):
                readings.append({'value':interac_mask[1],'line_numbers':list(range(prior+1,index+2))})
        # OCR may split a terminal block into brand, entry mode, amount and
        # number rows. Cross only recognized terminal rows, never arbitrary
        # product, loyalty or address text, and cap the search at six rows.
        numbered_mask = re.match(
            r'^\s*NO[.,:;]?\s+[*xX#-][*xX#\s-]{3,}?(\d{4})\b', line, re.I,
        )
        if numbered_mask:
            for prior in range(index - 1, max(-1, index - 7), -1):
                context = lines[prior].strip()
                if re.match(r'^CARD\s+(?:MC|VISA|MASTER\s*CARD|AMEX|DEBIT|INTERAC)\b', context, re.I):
                    readings.append({'value': numbered_mask[1],
                                     'line_numbers': list(range(prior + 1, index + 2))})
                    break
                if not re.fullmatch(r'(?:RF|CHIP|TAP|CONTACTLESS|[*xX#-]+|\$?\s*\d+\.\d{2}|RCPT\s+\d+)?', context, re.I):
                    break
        # A standalone mask is card evidence only directly after a printed
        # payment/card entry-mode label, never after a loyalty/member label.
        mask = re.fullmatch(r'\s*[*xX#-][*xX#\s-]{3,}(\d{4})\s*', line)
        if mask:
            for prior in range(index-1,max(-1,index-3),-1):
                if prior==index-2 and not re.fullmatch(r'\s*\$?\d+[.,]\d{2}\s*',lines[index-1]):
                    continue
                if re.fullmatch(r'\s*(?:chip|contactless|tap|card(?:\s+(?:number|no\.?))?|account(?:\s+(?:number|no\.?))?|visa|master\s*card|amex|(?:debit|credit)(?:\s+card)?)\s*[:#]?\s*(?:\$?\d+[.,]\d{2})?\s*',lines[prior],re.I):
                    readings.append({'value':mask[1],'line_numbers':list(range(prior+1,index+2))})
                    break
    return readings


def extract_card_last4(text: str) -> Optional[str]:
    values = {r['value'] for r in card_last4_evidence(text)}
    return next(iter(values)) if len(values) == 1 else None


def extract_payment_provenance(text: str) -> PaymentProvenance:
    priority_lines = [line for line in text.splitlines() if PAYMENT_EVIDENCE_RE.search(line)
                      and not re.search(r'\b(?:earn|learn|apply|rewards|points)\b',line,re.I)]
    terminal = {method for line in text.splitlines()
                if re.match(r'^\s*CARD\s+(?:TYPE\s*[:;]?\s*)?(?:MC|VISA|MASTER\s*CARD|AMEX|DEBIT|INTERAC)\b',line,re.I)
                and (method:=normalize_payment_method(line))}

    method: Optional[str] = next(iter(terminal)) if len(terminal)==1 else None
    for line in priority_lines if not terminal else ():
        candidate = normalize_payment_method(line)
        if candidate:
            method = candidate
            break

    # Filtering rows before extracting a card can falsely make unrelated rows
    # adjacent. Preserve the original payment-block boundaries.
    last4 = extract_card_last4(text)

    if method is None:
        for line in text.splitlines():
            if CASH_TENDER_RE.search(line):
                method = "Cash"
                break

    return PaymentProvenance(payment_method=method, card_last4=last4)
