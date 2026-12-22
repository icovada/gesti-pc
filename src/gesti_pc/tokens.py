"""Codici brevi e leggibili per URL stampati nei QR code (badge, vani del magazzino)."""

import secrets

# Crockford base32: niente I, L, O, U (si confondono o formano parole).
ALFABETO = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def nuovo_token(lunghezza: int) -> str:
    """Codice casuale maiuscolo: nel QR resta in modalità alfanumerica (più compatto)."""
    return "".join(secrets.choice(ALFABETO) for _ in range(lunghezza))


def normalizza_token(token: str) -> str:
    """Corregge gli errori tipici di chi digita il codice a mano (O→0, I/L→1)."""
    return token.upper().translate(str.maketrans("OIL", "011"))
