"""Sections: parts of a piece, holding the heads of their lines with plain
CONTAINS edges and never a timing origin; a Section held by another is played by it.
See _plans/sections.md."""

import pytest

from openmusickit.errors import GraphError
from openmusickit.graph.edge import EdgeType, OmkEdge, TimedEdge
from openmusickit.graph.graph import GraphMeta, OmkGraph
from openmusickit.objects.lyrics import parse_lyrics
from openmusickit.objects.part import LineGroup
from openmusickit.objects.section import Section
from openmusickit.systems.wsmn.temporal.symbols import half
from openmusickit.systems.wsmn.tonal.symbols import A, B, C, D, E, F, G
from tests.graph.helpers import notes, snapshot


@pytest.fixture
def refrain():
    """A refrain holding a tune, a groove and its words,
    with nothing said about how they line up."""
    graph = OmkGraph(GraphMeta())
    tune, groove, words = notes(C, D, E), notes(G, G, duration=half), parse_lyrics("sing it now")
    section = Section(kind="refrain")
    for line in (tune, groove, words):
        graph.add_line(line)
        graph.add_to_section(section, line[0])
    return graph, section, tune, groove, words


def ids(events) -> list:
    return sorted(str(event.id) for event in events)


# --- membership ------------------------------------------------------------------


def test_section_members_and_sections_of(refrain):
    graph, section, tune, groove, words = refrain
    assert ids(graph.section_members(section)) == ids([tune[0], groove[0], words[0]])
    for line in (tune, groove, words):
        assert list(graph.sections_of(line[0])) == [section]
    assert list(graph.sections_of(tune[1])) == []  # mid-line


def test_the_edges_are_plain_contains_edges(refrain):
    graph, section, tune, groove, words = refrain
    edge = graph.get_edge(section, tune[0], EdgeType.CONTAINS)
    assert type(edge) is OmkEdge and not isinstance(edge, TimedEdge)


def test_a_line_may_be_in_several_sections():
    graph = OmkGraph(GraphMeta())
    groove = notes(G, G)
    graph.add_line(groove)
    verse, chorus = Section(kind="verse"), Section(kind="chorus")
    graph.add_to_section(verse, groove[0])
    graph.add_to_section(chorus, groove[0])
    assert ids(graph.sections_of(groove[0])) == ids([verse, chorus])


def test_only_the_head_of_an_unbranched_line_is_held_and_only_once(refrain):
    graph, section, tune, groove, words = refrain
    with pytest.raises(GraphError, match="not the head of a line"):
        graph.add_to_section(section, tune[1])
    voice = notes(A, B)
    graph.add_line(voice)
    graph.add_branch(tune[1], voice[0])
    with pytest.raises(GraphError, match="branched"):
        graph.add_to_section(section, voice[0])
    with pytest.raises(GraphError):
        graph.add_to_section(section, tune[0])  # once per section


def test_a_sections_line_cannot_then_be_branched(refrain):
    graph, section, tune, groove, words = refrain
    with pytest.raises(GraphError, match="a group, a score or a section"):
        graph.add_branch(tune[0], groove[0])


# --- a Section is not a timing origin ------------------------------------------------


def test_a_section_is_not_a_timing_origin(refrain):
    graph, section, tune, groove, words = refrain
    with pytest.raises(GraphError):
        graph.relative_onset(tune[0], groove[0])  # two lines, no pin: the section relates nothing
    with pytest.raises(GraphError):
        graph.relative_onset(section, tune[0])
    graph.add_simultaneous(tune[0], groove[0])  # once a pin says how they line up
    assert graph.relative_onset(tune[0], groove[1]) == half


def test_a_group_in_a_section_still_times_its_lines(refrain):
    graph, section, tune, groove, words = refrain
    hands = LineGroup(name="Piano")
    graph.add_group(hands, [tune[0], groove[0]])
    assert graph.relative_onset(tune[0], groove[1]) == half
    assert list(graph.sections_of(tune[0])) == [section]


# --- what a section plays --------------------------------------------------------


def test_walk_section_covers_every_line_it_holds(refrain):
    graph, section, tune, groove, words = refrain
    voice = notes(A, B)
    graph.add_line(voice)
    graph.add_branch(tune[1], voice[0])  # a second voice comes along with its parent
    assert ids(graph.walk_section(section)) == ids(tune + groove + words + voice)


def test_a_section_held_by_another_is_played_by_it():
    graph = OmkGraph(GraphMeta())
    tune, bass = notes(C, D), notes(G)
    graph.add_line(tune)
    graph.add_line(bass)
    verse, second = Section(kind="verse"), Section(kind="verse", number=2)
    graph.add_to_section(verse, tune[0])
    graph.add_to_section(second, verse)
    graph.add_to_section(second, bass[0])
    assert ids(graph.walk_section(second)) == ids([verse, *tune, *bass])
    assert ids(graph.walk_section(verse)) == ids(tune)


def test_walk_section_yields_each_event_once():
    graph = OmkGraph(GraphMeta())
    tune = notes(C, D)
    graph.add_line(tune)
    verse, second = Section(kind="verse"), Section(kind="verse", number=2)
    graph.add_to_section(verse, tune[0])
    graph.add_to_section(second, verse)
    graph.add_to_section(second, tune[0])  # held directly and through the verse
    walked = list(graph.walk_section(second))
    assert len(walked) == 3 and ids(walked) == ids([verse, *tune])


def test_a_held_roadmap_is_walked_whole():
    graph = OmkGraph(GraphMeta())
    parts = [Section(kind=kind) for kind in ("exposition", "development", "recapitulation")]
    graph.add_line(parts)
    lines = [notes(C, D), notes(E, F), notes(C, D)]
    for part, line in zip(parts, lines, strict=True):
        graph.add_line(line)
        graph.add_to_section(part, line[0])
    movement = Section(name="Allegro")
    graph.add_to_section(movement, parts[0])
    assert ids(graph.walk_section(movement)) == ids(parts + [e for line in lines for e in line])


# --- a section never holds itself -------------------------------------------------


def test_a_section_cannot_hold_itself():
    graph = OmkGraph(GraphMeta())
    section = Section()
    graph.add_node(section)
    with pytest.raises(GraphError, match="would hold itself"):
        graph.add_to_section(section, section)


def test_a_cycle_through_held_sections_is_refused():
    graph = OmkGraph(GraphMeta())
    a, b, c = Section(name="a"), Section(name="b"), Section(name="c")
    graph.add_to_section(a, b)
    graph.add_to_section(b, c)
    before = snapshot(graph)
    with pytest.raises(GraphError, match="would hold itself"):
        graph.add_to_section(c, a)
    assert snapshot(graph) == before


def test_a_cycle_through_a_held_roadmap_is_refused():
    graph = OmkGraph(GraphMeta())
    first, last = Section(name="first"), Section(name="last")
    graph.add_line([first, last])
    movement = Section(name="movement")
    graph.add_to_section(movement, first)
    with pytest.raises(GraphError, match="would hold itself"):
        graph.add_to_section(last, movement)  # the roadmap from `first` reaches `last`


def test_a_walk_ends_on_a_cycle_that_bypassed_the_check():
    graph = OmkGraph(GraphMeta())
    a, b = Section(name="a"), Section(name="b")
    graph.add_to_section(a, b)
    graph.add_edge(b, a, EdgeType.CONTAINS)  # as a file read from disk could hold
    assert ids(graph.walk_section(a)) == ids([b])


# --- lifecycle ----------------------------------------------------------------------


def test_removing_the_section_frees_its_lines():
    graph = OmkGraph(GraphMeta())
    tune, groove = notes(C, D), notes(G)
    graph.add_line(tune)
    graph.add_line(groove)
    before = snapshot(graph)
    section = Section(kind="refrain")
    graph.add_to_section(section, tune[0])
    graph.add_to_section(section, groove[0])
    graph.remove_node(section)
    assert snapshot(graph) == before
    assert list(graph.sections_of(tune[0])) == []
