"""Interactive quantity helpers."""

from __future__ import annotations

from typing import Callable


InputFn = Callable[[str], str]
PrintFn = Callable[[str], None]


def prompt_positive_int(
    prompt: str,
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
) -> int:
    while True:
        answer = input_fn(prompt).strip()
        try:
            value = int(answer)
        except ValueError:
            print_fn("Enter a whole number.")
            continue
        if value > 0:
            return value
        print_fn("Enter a number greater than zero.")


def prompt_nonnegative_int(
    prompt: str,
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
) -> int:
    while True:
        answer = input_fn(prompt).strip()
        try:
            value = int(answer)
        except ValueError:
            print_fn("Enter a whole number.")
            continue
        if value >= 0:
            return value
        print_fn("Enter zero or a positive number.")
