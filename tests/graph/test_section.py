"""Sections: parts of a piece, holding the heads of their lines with plain
CONTAINS edges and never a timing origin; a Section held by another is played by it.
Sections joined by NEXT are a roadmap, in play order, and never mix with other events.
See _plans/sections.md."""

import pytest

from openmusickit.errors import GraphError
from openmusickit.graph.edge import EdgeType, OmkEdge, TimedEdge
from openmusickit.graph.graph import GraphMeta, OmkGraph
from openmusickit.objects.lyrics import parse_lyrics
from openmusickit.objects.part import LineGroup
from openmusickit.objects.score import Score
from openmusickit.objects.section import Section
from openmusickit.systems.wsmn.temporal.metrical_duration import MetricalDuration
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


# --- the roadmap -----------------------------------------------------------------


@pytest.fixture
def strophic():
    """Three verses of one tune, each with its own words, and a refrain after each,
    unrolled: every pass is a Section in the roadmap,
    holding the Verse or the Refrain (neither in the roadmap), and a verse its words."""
    graph = OmkGraph(GraphMeta())
    tune, refrain_tune = notes(C, D, E), notes(G, F, E)
    texts = [parse_lyrics(text) for text in ("one two three", "four five six", "sev-en eight")]
    graph.add_line(tune)
    graph.add_line(refrain_tune)
    for text in texts:
        graph.add_line(text)
        graph.zip_lyrics_to_objects(text[0], tune[0])  # every verse is sung to the one tune
    verse, refrain = Section(kind="verse"), Section(kind="refrain")
    graph.add_to_section(verse, tune[0])
    graph.add_to_section(refrain, refrain_tune[0])
    passes = []
    for number, text in enumerate(texts, start=1):
        verse_pass, refrain_pass = Section(kind="verse", number=number), Section(kind="refrain")
        graph.add_to_section(verse_pass, verse)
        graph.add_to_section(verse_pass, text[0])
        graph.add_to_section(refrain_pass, refrain)
        passes += [verse_pass, refrain_pass]
    graph.add_line(passes)
    return graph, passes, verse, refrain, tune, refrain_tune, texts


def test_the_roadmap_is_the_play_order(strophic):
    graph, passes, verse, refrain, tune, refrain_tune, texts = strophic
    assert [section.name for section in graph.walk_line(passes[0])] == [
        "verse 1", "refrain", "verse 2", "refrain", "verse 3", "refrain"
    ]  # fmt: skip


def test_each_verse_sings_its_own_words_to_the_one_tune(strophic):
    graph, passes, verse, refrain, tune, refrain_tune, texts = strophic
    for verse_pass, text in zip(passes[0::2], texts, strict=True):
        assert ids(graph.walk_section(verse_pass)) == ids([verse, *tune, *text])
    for refrain_pass in passes[1::2]:
        assert ids(graph.walk_section(refrain_pass)) == ids([refrain, *refrain_tune])


def test_rearranging_the_roadmap_leaves_the_music_alone():
    graph = OmkGraph(GraphMeta())
    chorus_tune, ad_lib = notes(G, A, B), notes(D, E)
    graph.add_line(chorus_tune)
    graph.add_line(ad_lib)
    chorus = Section(kind="chorus")
    graph.add_to_section(chorus, chorus_tune[0])
    names = ["intro", "verse", "chorus", "verse", "chorus", "bridge", "chorus", "chorus", "outro"]
    roadmap = [Section(kind=name) for name in names]  # the verses have no music yet
    graph.add_line(roadmap)
    for section in roadmap:
        if section.kind == "chorus":
            graph.add_to_section(section, chorus)
    graph.add_to_section(roadmap[7], ad_lib[0])  # the last chorus adds an ad-lib line
    graph.remove_node(roadmap[6])  # cut the third chorus
    graph.add_next(roadmap[5], roadmap[7])
    assert [section.kind for section in graph.walk_line(roadmap[0])] == [
        "intro", "verse", "chorus", "verse", "chorus", "bridge", "chorus", "outro"
    ]  # fmt: skip
    assert ids(graph.walk_section(roadmap[7])) == ids([chorus, *chorus_tune, *ad_lib])
    assert ids(graph.walk_section(roadmap[2])) == ids([chorus, *chorus_tune])


def test_a_roadmap_may_loop():
    graph = OmkGraph(GraphMeta())
    first, second = Section(name="first"), Section(name="second")
    graph.add_line([first, second])
    graph.add_next(second, first)
    assert [section.name for section in graph.walk_line(first)] == ["first", "second"]  # one pass
    assert graph.get_next(second) is first


def test_stated_lengths_give_onsets_along_the_roadmap():
    graph = OmkGraph(GraphMeta())
    intro = Section(name="Intro", duration=MetricalDuration(8, 1))
    verse = Section(kind="verse", duration=MetricalDuration(16, 1))
    chorus, outro = Section(kind="chorus"), Section(name="Outro")
    graph.add_line([intro, verse, chorus, outro])
    assert graph.relative_onset(intro, chorus).rational_length == 24
    with pytest.raises(GraphError):
        graph.relative_onset(intro, outro)  # the chorus is as long as its music, not yet known


def test_walk_score_plays_what_the_sections_hold_once_each(strophic):
    graph, passes, verse, refrain, tune, refrain_tune, texts = strophic
    score = Score(title="Hymn")
    graph.add_line_to_score(score, passes[0])
    walked = list(graph.walk_score(score))
    words = [syllable for text in texts for syllable in text]
    expected = [*passes, verse, refrain, *tune, *refrain_tune, *words]
    assert len(walked) == len(expected) and ids(walked) == ids(expected)


@pytest.mark.parametrize("section_first", [True, False])
def test_next_never_joins_a_section_to_another_event(section_first):
    graph = OmkGraph(GraphMeta())
    section, (note,) = Section(kind="verse"), notes(C)
    graph.add_node(section)
    graph.add_node(note)
    before = snapshot(graph)
    pair = [section, note] if section_first else [note, section]
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.add_next(*pair)
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.add_line(pair)
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.add_line([*pair, *notes(D)] if section_first else [*notes(D), *pair])
    assert snapshot(graph) == before


def test_an_insert_that_would_mix_a_chain_changes_nothing():
    graph = OmkGraph(GraphMeta())
    tune, roadmap = notes(C, D), [Section(name="a"), Section(name="b")]
    graph.add_line(tune)
    graph.add_line(roadmap)
    before = snapshot(graph)
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.insert_event(Section(name="x"), tune[0], tune[1])
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.insert_event(notes(E)[0], roadmap[0], roadmap[1])
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.insert_line_from_list(notes(E, F), roadmap[0], roadmap[1])
    with pytest.raises(GraphError, match="NEXT cannot join"):
        graph.insert_line_from_list([Section(name="y")], tune[0], tune[1])
    assert snapshot(graph) == before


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


def test_a_next_that_would_make_a_section_hold_itself_is_refused():
    graph = OmkGraph(GraphMeta())
    first, last = Section(name="first"), Section(name="last")
    graph.add_line([first, last])
    movement = Section(name="movement")
    graph.add_to_section(movement, first)
    before = snapshot(graph)
    with pytest.raises(GraphError, match="would make .* hold itself"):
        graph.add_next(last, movement)  # the movement's roadmap would lead back into it
    with pytest.raises(GraphError, match="would make .* hold itself"):
        graph.insert_event(movement, first, last)
    with pytest.raises(GraphError, match="would make .* hold itself"):
        graph.insert_line_from_list([Section(name="x"), movement], first, last)
    assert snapshot(graph) == before
    graph.add_next(last, first)  # a roadmap that loops is still allowed
    assert [section.name for section in graph.walk_line(first)] == ["first", "last"]


def test_a_section_is_never_branched():
    graph = OmkGraph(GraphMeta())
    tune, section = notes(C, D), Section(kind="verse")
    graph.add_line(tune)
    graph.add_node(section)
    before = snapshot(graph)
    with pytest.raises(GraphError, match="A branch cannot join"):
        graph.add_branch(tune[1], section)
    with pytest.raises(GraphError, match="A branch cannot join"):
        graph.add_branch(section, Section(kind="chorus"))
    assert snapshot(graph) == before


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
