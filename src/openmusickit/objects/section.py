from dataclasses import dataclass

from openmusickit.objects.omk_object import SequentialEvent


@dataclass(kw_only=True, slots=True)
class Section(SequentialEvent):
    """A part of a piece (a verse, a refrain, an exposition, an alap):
    the lines that sound in it,
    placed in a roadmap that says in what order the parts are played.

    A Section holds the heads of its lines with plain CONTAINS edges
    (`OmkGraph.add_to_section`;
    `section_members`, `sections_of` and `walk_section` read them back).
    It is not a timing origin:
    holding two lines says nothing about when either starts,
    so a refrain can have a chord line, a groove and some words
    before anyone has said how they line up.
    Pins and groups align them, as anywhere else.
    A line may be held by any number of sections
    (one groove under both verse and chorus).

    Sections are put in play order with NEXT,
    as the events of a line are.
    That chain is the roadmap:
    its head is where a performance begins,
    and it may loop.
    A roadmap holds only Sections,
    and a line of other events holds none.
    Each time a section is played there is a Section in the roadmap.
    Music heard more than once can be held once,
    in a Section outside the roadmap that each pass holds
    along with whatever is its own (the words of verse 2, a last-chorus descant).
    A Section that holds another plays it,
    as one that holds the head of a roadmap plays that roadmap
    (a movement holding its exposition, development and recapitulation).

    `duration` is None when the section is as long as its music,
    or states a length, such as an eight-bar intro sketched before any music.
    `kind` and `number` say what it is in the piece's own terms
    ("verse", "refrain", "A", "jhala"),
    and `name` defaults to "<kind> <number>" when a kind is given.
    All three are free text, because each tradition names its sections its own way.

    >>> Section(kind="verse", number=2)
    Section(duration=None, kind='verse', number=2, name='verse 2')
    >>> Section(kind="refrain").name, Section(name="Intro").name, Section().name
    ('refrain', 'Intro', None)
    >>> from openmusickit.systems.wsmn.temporal.metrical_duration import MetricalDuration
    >>> Section(name="Intro", duration=MetricalDuration(8, 1)).duration
    MetricalDuration(8, 1)
    """

    kind: str | None = None
    number: int | None = None
    name: str | None = None

    def __post_init__(self):
        if self.name is None and self.kind is not None:
            parts = (self.kind, self.number)
            self.name = " ".join(str(part) for part in parts if part is not None)
