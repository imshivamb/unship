"""Reading-time estimates for saved items."""

import math

WORDS_PER_MINUTE = 230
CHARS_PER_MINUTE = 1_500


def estimate_read_minutes(word_count: int) -> int:
    """Minutes to read an article of ``word_count`` words; at least one minute."""
    return max(1, math.ceil(word_count / WORDS_PER_MINUTE))


def estimate_read_minutes_by_chars(text: str) -> int:
    """Minutes to read ``text`` judged by its length in characters; at least one minute."""
    return max(1, math.ceil(len(text) / CHARS_PER_MINUTE))
