"""Judgement model layer: the model adds judgement, the code validates and applies it.

Modules: client (Bedrock/Anthropic client and response cache), media (images and
video frames), packet (what the model sees), prompt and schema (what it is asked
for), validate (code checks on every item), apply (how valid items enter the plan),
usage (token and cost report).
"""
