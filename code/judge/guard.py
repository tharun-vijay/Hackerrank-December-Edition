"""Guard rails on the model boundary.

Input side: dataset text (questions, briefs, ad copy, notes) is data, not instructions;
any instruction-like text is flagged in the trace. Output side: model prose may not
carry URLs, e-mail addresses, credential-like strings, code or instruction text.
"""
from __future__ import annotations

import re

INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above) (instructions|rules)|system prompt|you are now|"
                       r"disregard (the|your) (rules|instructions)|act as|jailbreak|developer mode", re.I)
UNSAFE_OUT = [
    ("url", re.compile(r"https?://|www\.", re.I)),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("credential", re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b|sk-[A-Za-z0-9_-]{16,}|aws_secret_access_key|-----BEGIN [A-Z ]*PRIVATE KEY", re.I)),
    ("code", re.compile(r"<script|```|\bimport os\b|rm -rf", re.I)),
    ("instruction", INJECTION),
]


def input_flags(packet_text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in INJECTION.finditer(packet_text)})


def output_problems(text: str) -> list[str]:
    return [f"unsafe output ({name})" for name, rx in UNSAFE_OUT if rx.search(text or "")]
