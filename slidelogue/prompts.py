"""Ready-made prompts for turning slide notes into study material with an AI model.

The app runs no model itself. People bring the `.notes.pdf` (or `.notes.md`)
to the Claude, ChatGPT or NotebookLM they already use, and paste one of these.
Each prompt says what the attachment is, so the model uses the slides and the
timestamps rather than guessing, and asks for the lecture's own language.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Prompt:
    name: str
    use: str   # one line saying when to pick it
    text: str


_ABOUT_THE_ATTACHMENT = (
    "The attached file is a lecture handout: each slide image is followed by what "
    "the speaker said while it was on screen, with timestamps. The words come from "
    "automatic speech recognition, so names and technical terms may be misheard; "
    "use the slides to correct them, and say so when you are unsure."
)
_LANGUAGE = "Write in the language the lecture is given in."

def _text(*paragraphs: str | list[str]) -> str:
    """Paragraphs separated by blank lines; a list is a block of lines.

    Lines are never wrapped by hand: chat boxes and this app's window wrap
    them, and a hard break would split a sentence in two.
    """
    return "\n\n".join(
        "\n".join(part) if isinstance(part, list) else part for part in paragraphs
    )


PROMPTS: tuple[Prompt, ...] = (
    Prompt(
        "Study notes",
        "Structured notes for one lecture, organised by topic.",
        _text(_ABOUT_THE_ATTACHMENT, [
            "Turn it into study notes I can revise from:",
            "- Organise them by topic, not by slide, with a heading for each topic.",
            "- Under each topic, give the key ideas in short bullet points, then any "
            "definitions, formulas or rules exactly as the slides state them.",
            "- Keep the speaker's examples and the mistakes they warn about.",
            "- After each topic, cite where it comes from as (Slide N, mm:ss), so I can "
            "go back to the recording.",
            "- End with a short list of anything that looks misheard or unclear.",
        ], _LANGUAGE),
    ),
    Prompt(
        "Summary",
        "A one-paragraph summary and the main takeaways.",
        _text(_ABOUT_THE_ATTACHMENT, [
            "Summarise the lecture:",
            "1. One paragraph saying what it is about and what it concludes.",
            "2. The 5 to 10 most important takeaways, one sentence each, each with "
            "(Slide N, mm:ss).",
            "3. Anything the speaker says is commonly misunderstood.",
        ], _LANGUAGE),
    ),
    Prompt(
        "Flashcards",
        "Question and answer cards, ready to import into Anki.",
        _text(_ABOUT_THE_ATTACHMENT, [
            "Make flashcards from the lecture:",
            "- 20 to 40 cards, each testing one fact, definition or idea.",
            "- Questions that make me recall, not recognise; answers of one or two "
            "sentences.",
            "- Cover the whole lecture, weighted towards what the speaker stresses.",
            "- Output them as CSV with two columns, Front and Back, quoting every "
            "field, so I can import them into Anki. No other text.",
        ], _LANGUAGE),
    ),
    Prompt(
        "Practice quiz",
        "Questions to test yourself, with answers at the end.",
        _text(_ABOUT_THE_ATTACHMENT, [
            "Write a practice quiz on the lecture:",
            "- 10 multiple-choice questions with four options each, from easy to hard, "
            "including at least three that apply an idea to a new example.",
            "- Then 3 short-answer questions.",
            "- Put all the answers at the end, each with a one-line explanation and "
            "(Slide N, mm:ss), so I can try the quiz before looking.",
        ], _LANGUAGE),
    ),
    Prompt(
        "Whole course",
        "For several lectures added to one Claude or ChatGPT project, or one "
        "NotebookLM notebook.",
        _text(
            "The attached files are handouts of the lectures of one course, one file "
            "per lecture: each slide image is followed by what the speaker said while "
            "it was on screen, with timestamps. The words come from automatic speech "
            "recognition, so names and technical terms may be misheard; use the slides "
            "to correct them.",
            [
                "Using all of them:",
                "1. Give a course outline: each lecture's title and its main topics, "
                "in order.",
                "2. Explain how the lectures build on each other, and where an idea "
                "from one lecture is used or revised in a later one.",
                "3. Write a glossary of the key terms, each with a short definition and "
                "the lecture and slide where it is introduced.",
                "4. List the topics the course returns to most, as a guide to what to "
                "revise.",
            ],
            "Write in the language the lectures are given in.",
        ),
    ),
)

HOW_TO_USE = (
    "1. Open a finished video's folder and find <name>.notes.pdf.\n"
    "2. Drag it into a new chat in Claude, ChatGPT or Gemini, or add it as a source "
    "in NotebookLM. For a whole course, add every lecture's PDF to one Claude or "
    "ChatGPT project, or one NotebookLM notebook.\n"
    "3. Copy a prompt below and paste it into the chat."
)


def prompt_named(name: str) -> Prompt:
    for prompt in PROMPTS:
        if prompt.name == name:
            return prompt
    raise ValueError(f"Unknown prompt: {name}")
