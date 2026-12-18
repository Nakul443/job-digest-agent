"""Mapping of confirmed sender email addresses to source site names."""

# USER CONFIGURATION:
# Add confirmed sender email addresses (lowercase) as keys, mapped to source names:
# e.g.:
# "jobalerts-noreply@linkedin.com": "linkedin",
# "alerts@naukri.com": "naukri",
# "alert@indeed.com": "indeed",
SENDER_TO_SOURCE: dict[str, str] = {
    # <--- ADD CONFIRMED SENDER ADDRESSES HERE --->
}


def get_sender_to_source_mapping() -> dict[str, str]:
    """Return the sender-to-source dictionary."""
    return SENDER_TO_SOURCE


def get_source_for_sender(
    sender: str | None, mapping: dict[str, str] | None = None
) -> str | None:
    """Return the source name for a given sender address, or None if unknown."""
    if not sender:
        return None
    source_map = mapping if mapping is not None else SENDER_TO_SOURCE
    sender_clean = sender.lower().strip()
    # Check exact match or extracted email in brackets: "Name <email@domain.com>"
    if sender_clean in source_map:
        return source_map[sender_clean]
    if "<" in sender_clean and ">" in sender_clean:
        addr = sender_clean.split("<")[-1].split(">")[0].strip()
        if addr in source_map:
            return source_map[addr]
    return None
