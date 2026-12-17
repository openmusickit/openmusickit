"""A rule-based state machine over the graph: random sequences of adding
events, appending, branching, pinning, grouping and removing, with the same
sequence applied to an `OmkGraph` on `RustworkxAdapter` and one on the
dict-backed reference adapter, and a small model of lines, branches and
groups kept beside them.
Sections join in: roadmaps appended to and joined end to head, sections
holding line heads and roadmap heads, a Score holding roadmaps, and NEXTs
that would mix a Section with another event, which must be refused.
A hold or a join that would make a section hold itself must be refused too.

After every step: the two adapters agree on the snapshot; NEXT degree is at
most one each way and matches the model; every event is at zero onset from
itself; consecutive onsets follow durations; every walk terminates within
the node count; `check_alignment` runs.
No NEXT joins a Section to another event; no section holds itself;
`walk_section` and `walk_score` yield what the model says, each event once.

The generator never makes a NEXT cycle (it only appends to a tail), never
branches a head from its own tree, and puts a head in at most one group:
the model tracks lines by head and tail, which a cycle has neither of. Walkers do stop on cycles (see
`test_graph_properties.py`); teaching the model cycles is a follow-up.
Pins may go anywhere.

Every `sampled_from` here draws from a list in insertion order. Hypothesis
records a draw as an index and compares runs that share a prefix of choices,
so the index must name the same thing in every run; event ids are random
uuids, and ordering anything by id (a set of ids, `sorted(..., key=str)`)
would make the same index pick a different item each run and trip
`FlakyStrategyDefinition`.

Run with `uv run pytest --hypothesis-profile=thorough` for 2,000 runs.
"""

import itertools
import warnings
from uuid import UUID

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from openmusickit.errors import GraphError
from openmusickit.graph.edge import EdgeType
from openmusickit.graph.graph import GraphMeta, OmkGraph
from openmusickit.objects.note_event import NoteEvent
from openmusickit.objects.part import LineGroup
from openmusickit.objects.score import Score
from openmusickit.objects.section import Section
from openmusickit.systems.wsmn.temporal.symbols import eighth, half, quarter
from openmusickit.values.time.duration import ZeroDuration
from tests.graph.dict_adapter import DictAdapter
from tests.graph.helpers import snapshot
from tests.strategies import note_events


class GraphModel(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.rx = OmkGraph(GraphMeta())
        self.ref = OmkGraph(GraphMeta(), graph_engine=DictAdapter())
        self.graphs = (self.rx, self.ref)
        self.events: dict[UUID, NoteEvent] = {}
        self.next: dict[UUID, UUID | None] = {}
        self.prev: dict[UUID, UUID | None] = {}
        self.parent: dict[UUID, UUID | None] = {}  # branch parent of a head
        self.pins: list[tuple[UUID, UUID]] = []  # insertion order, see the module docstring
        self.groups: dict[UUID, LineGroup] = {}
        self.group_of: dict[UUID, UUID | None] = {}  # group a head is a line of
        self.sections: dict[UUID, Section] = {}
        self.section_next: dict[UUID, UUID | None] = {}
        self.section_prev: dict[UUID, UUID | None] = {}
        self.holds: list[tuple[UUID, UUID]] = []  # (section, head), insertion order
        self.score = Score(title="Model")
        self.scored: list[UUID] = []  # roadmap heads the score holds
        for graph in self.graphs:
            graph.add_node(self.score)

    # --- the model ---

    def _root(self, event: NoteEvent) -> UUID:
        """The top of the tree of lines and branches `event` hangs from."""
        node = event.id
        while True:
            up = self.prev[node] if self.prev[node] is not None else self.parent[node]
            if up is None:
                return node
            node = up

    def _tails(self) -> list[NoteEvent]:
        return [e for e in self.events.values() if self.next[e.id] is None]

    def _heads(self) -> list[NoteEvent]:
        return [e for e in self.events.values() if self.prev[e.id] is None]

    def _free_heads(self) -> list[NoteEvent]:
        return [e for e in self._heads() if self.parent[e.id] is None]

    def _loose_heads(self) -> list[NoteEvent]:
        """Heads that are neither branched, nor in a group, nor held by a section."""
        held = {head for _, head in self.holds}
        return [e for e in self._free_heads() if self.group_of[e.id] is None and e.id not in held]

    def _node(self, node_id: UUID) -> NoteEvent | Section:
        return self.sections[node_id] if node_id in self.sections else self.events[node_id]

    def _section_tails(self) -> list[Section]:
        return [s for s in self.sections.values() if self.section_next[s.id] is None]

    def _section_heads(self) -> list[Section]:
        return [s for s in self.sections.values() if self.section_prev[s.id] is None]

    def _hold_pairs(self) -> list[tuple[Section, NoteEvent | Section]]:
        """Every (section, head) the graph might be asked to join: a head of an
        unbranched line of events, or of a roadmap, not already held by that section."""
        heads = [*self._free_heads(), *self._section_heads()]
        return [
            (section, head)
            for section in self.sections.values()
            for head in heads
            if (section.id, head.id) not in self.holds
        ]

    def _played(self, head: UUID, seen: set[UUID]) -> None:
        """Adds to `seen` everything a walk from `head` plays: the line, the lines
        branched from it, and what each Section met holds."""
        node: UUID | None = head
        while node is not None and node not in seen:
            seen.add(node)
            if node in self.sections:
                for section, held in self.holds:
                    if section == node:
                        self._played(held, seen)
                node = self.section_next[node]
            else:
                for child, parent in self.parent.items():
                    if parent == node:
                        self._played(child, seen)
                node = self.next[node]

    def _branch_pairs(self) -> list[tuple[NoteEvent, NoteEvent]]:
        return [
            (parent, head)
            for head in self._loose_heads()
            for parent in self.events.values()
            if parent is not head and self._root(parent) != head.id
        ]

    def _next_pairs(self) -> list[tuple[NoteEvent, NoteEvent]]:
        return [(a, self.events[b]) for a in self.events.values() if (b := self.next[a.id])]

    def _branch_edges(self) -> list[tuple[NoteEvent, NoteEvent]]:
        return [
            (self.events[p], head) for head in self.events.values() if (p := self.parent[head.id])
        ]

    def _register(self, event: NoteEvent) -> None:
        self.events[event.id] = event
        self.next[event.id] = self.prev[event.id] = self.parent[event.id] = None
        self.group_of[event.id] = None

    # --- rules ---

    @rule(event=note_events(unpitched=True))
    def add_node(self, event):
        for graph in self.graphs:
            graph.add_node(event)
        self._register(event)

    @precondition(lambda self: self._tails())
    @rule(data=st.data(), event=note_events(unpitched=True))
    def append_next(self, data, event):
        tail = data.draw(st.sampled_from(self._tails()))
        for graph in self.graphs:
            graph.add_next(tail, event)
        self._register(event)
        self.next[tail.id], self.prev[event.id] = event.id, tail.id

    @precondition(lambda self: self._branch_pairs())
    @rule(data=st.data(), displacement=st.sampled_from([None, quarter, -eighth]))
    def branch(self, data, displacement):
        parent, head = data.draw(st.sampled_from(self._branch_pairs()))
        for graph in self.graphs:
            graph.add_branch(parent, head, displacement=displacement)
        self.parent[head.id] = parent.id

    @precondition(lambda self: len(self.events) >= 2)
    @rule(data=st.data(), displacement=st.sampled_from([None, quarter, -eighth]))
    def pin(self, data, displacement):
        events = list(self.events.values())
        a = data.draw(st.sampled_from(events))
        b = data.draw(st.sampled_from([e for e in events if e is not a]))
        if (a.id, b.id) in self.pins:
            return
        for graph in self.graphs:
            graph.add_simultaneous(a, b, displacement=displacement)
        self.pins.append((a.id, b.id))

    @precondition(lambda self: self._loose_heads())
    @rule(data=st.data(), displacement=st.sampled_from([None, quarter, -eighth]))
    def group_lines(self, data, displacement):
        heads = data.draw(
            st.lists(st.sampled_from(self._loose_heads()), min_size=1, unique_by=lambda e: e.id)
        )
        group = LineGroup()
        for graph in self.graphs:
            graph.add_group(group, heads[:-1])
            graph.add_to_group(group, heads[-1], displacement=displacement)
        self.groups[group.id] = group
        for head in heads:
            self.group_of[head.id] = group.id

    @precondition(lambda self: self.events)
    @rule(data=st.data())
    def remove_node(self, data):
        event = data.draw(st.sampled_from(list(self.events.values())))
        for graph in self.graphs:
            graph.remove_node(event)
        for table in (self.next, self.prev, self.parent):
            for key, value in table.items():
                if value == event.id:
                    table[key] = None
            del table[event.id]
        del self.group_of[event.id]
        self.pins = [pair for pair in self.pins if event.id not in pair]
        self.holds = [pair for pair in self.holds if event.id not in pair]
        del self.events[event.id]

    @precondition(lambda self: self.groups)
    @rule(data=st.data())
    def remove_group(self, data):
        group = data.draw(st.sampled_from(list(self.groups.values())))
        for graph in self.graphs:
            graph.remove_node(group)
        for head, member_of in self.group_of.items():
            if member_of == group.id:
                self.group_of[head] = None
        del self.groups[group.id]

    @precondition(lambda self: self._next_pairs())
    @rule(data=st.data())
    def remove_next(self, data):
        a, b = data.draw(st.sampled_from(self._next_pairs()))
        for graph in self.graphs:
            graph.remove_edge(graph.get_edge(a, b, EdgeType.NEXT))
        self.next[a.id] = self.prev[b.id] = None

    @precondition(lambda self: self._branch_edges())
    @rule(data=st.data())
    def remove_branch(self, data):
        parent, head = data.draw(st.sampled_from(self._branch_edges()))
        for graph in self.graphs:
            graph.remove_edge(graph.get_edge(parent, head, EdgeType.BRANCHES))
        self.parent[head.id] = None

    @precondition(lambda self: self.pins)
    @rule(data=st.data())
    def remove_pin(self, data):
        a_id, b_id = data.draw(st.sampled_from(self.pins))
        a, b = self.events[a_id], self.events[b_id]
        for graph in self.graphs:
            graph.remove_edge(graph.get_edge(a, b, EdgeType.SIMULTANEOUS))
        self.pins.remove((a_id, b_id))

    @rule(duration=st.sampled_from([None, quarter, half]))
    def add_section(self, duration):
        section = Section(kind="verse", duration=duration)
        for graph in self.graphs:
            graph.add_node(section)
        self.sections[section.id] = section
        self.section_next[section.id] = self.section_prev[section.id] = None

    @precondition(lambda self: self._section_tails())
    @rule(data=st.data(), duration=st.sampled_from([None, quarter, half]))
    def append_section(self, data, duration):
        tail = data.draw(st.sampled_from(self._section_tails()))
        section = Section(kind="chorus", duration=duration)
        for graph in self.graphs:
            graph.add_next(tail, section)
        self.sections[section.id] = section
        self.section_next[tail.id], self.section_prev[section.id] = section.id, tail.id
        self.section_next[section.id] = None

    def _held_by(self, section: UUID) -> set[UUID]:
        """Everything `section` plays, in the model."""
        seen = {section}
        for holder, held in self.holds:
            if holder == section:
                self._played(held, seen)
        return seen - {section}

    def _join_pairs(self) -> list[tuple[Section, Section]]:
        """(tail, head) of two roadmaps, the head neither held nor in the score,
        that would not close a loop (the model has no loops)."""
        held = {head for _, head in self.holds}
        pairs = []
        for head in self._section_heads():
            if head.id in held or head.id in self.scored:
                continue
            roadmap, node = set(), head.id
            while node is not None:
                roadmap.add(node)
                node = self.section_next[node]
            pairs += [(tail, head) for tail in self._section_tails() if tail.id not in roadmap]
        return pairs

    @precondition(lambda self: self._join_pairs())
    @rule(data=st.data())
    def join_roadmaps(self, data):
        tail, head = data.draw(st.sampled_from(self._join_pairs()))
        played: set[UUID] = set()
        self._played(head.id, played)
        if any(tail.id in self._held_by(s) for s in played if s in self.sections):
            before = snapshot(self.rx)
            for graph in self.graphs:
                try:
                    graph.add_next(tail, head)
                except GraphError as error:
                    assert "hold itself" in str(error)
                else:
                    raise AssertionError("a NEXT made a section hold itself")
            assert snapshot(self.rx) == before
            return
        for graph in self.graphs:
            graph.add_next(tail, head)
        self.section_next[tail.id], self.section_prev[head.id] = head.id, tail.id

    @precondition(lambda self: self._hold_pairs())
    @rule(data=st.data())
    def hold(self, data):
        section, head = data.draw(st.sampled_from(self._hold_pairs()))
        reached: set[UUID] = set()
        self._played(head.id, reached)
        if section.id in reached:  # the section would hold itself
            before = snapshot(self.rx)
            for graph in self.graphs:
                try:
                    graph.add_to_section(section, head)
                except GraphError as error:
                    assert "would hold itself" in str(error)
                else:
                    raise AssertionError("a containment cycle was allowed")
            assert snapshot(self.rx) == before
            return
        for graph in self.graphs:
            graph.add_to_section(section, head)
        self.holds.append((section.id, head.id))

    @precondition(lambda self: [s for s in self._section_heads() if s.id not in self.scored])
    @rule(data=st.data())
    def score_a_roadmap(self, data):
        heads = [s for s in self._section_heads() if s.id not in self.scored]
        head = data.draw(st.sampled_from(heads))
        for graph in self.graphs:
            graph.add_line_to_score(self.score, head)
        self.scored.append(head.id)

    @precondition(lambda self: self.sections and self.events)
    @rule(data=st.data())
    def mixed_next_is_refused(self, data):
        section = data.draw(st.sampled_from(list(self.sections.values())))
        event = data.draw(st.sampled_from(list(self.events.values())))
        before = snapshot(self.rx)
        for graph in self.graphs:
            for pair in ((section, event), (event, section)):
                try:
                    graph.add_next(*pair)
                except GraphError as error:
                    assert "NEXT cannot join" in str(error)
                else:
                    raise AssertionError("a NEXT joined a Section to another event")
        assert snapshot(self.rx) == before

    @precondition(lambda self: self.sections)
    @rule(data=st.data())
    def remove_section(self, data):
        section = data.draw(st.sampled_from(list(self.sections.values())))
        for graph in self.graphs:
            graph.remove_node(section)
        for table in (self.section_next, self.section_prev):
            for key, value in table.items():
                if value == section.id:
                    table[key] = None
            del table[section.id]
        self.holds = [pair for pair in self.holds if section.id not in pair]
        self.scored = [head for head in self.scored if head != section.id]
        del self.sections[section.id]

    # --- invariants ---

    @invariant()
    def adapters_agree(self):
        assert snapshot(self.rx) == snapshot(self.ref)
        nodes = len(self.events) + len(self.groups) + len(self.sections) + 1  # and the score
        assert self.rx._graph.num_nodes() == nodes
        assert self.rx.is_equivalent(self.ref)

    @invariant()
    def next_is_one_in_one_out_and_matches_the_model(self):
        for event in self.events.values():
            assert len(list(self.rx._graph.out_edges(event, EdgeType.NEXT))) <= 1
            assert len(list(self.rx._graph.in_edges(event, EdgeType.NEXT))) <= 1
            following = self.rx.get_next(event)
            assert (following.id if following else None) == self.next[event.id]
            previous = self.rx.get_previous(event)
            assert (previous.id if previous else None) == self.prev[event.id]

    @invariant()
    def every_event_is_at_zero_from_itself(self):
        for event in self.events.values():
            assert self.rx.relative_onset(event, event) == ZeroDuration()

    @invariant()
    def consecutive_onsets_follow_durations(self):
        for a, b in self._next_pairs():
            if a.duration is not None:
                assert self.rx.relative_onset(a, b) == a.duration
                assert self.rx.relative_onset(b, a) == -a.duration

    @invariant()
    def walks_terminate_within_the_node_count(self):
        n = len(self.events)
        for head in self._heads():
            assert len(list(itertools.islice(self.rx.walk_line(head), n + 1))) <= n
        for root in self._free_heads():
            assert len(list(itertools.islice(self.rx.walk_span(root), n + 1))) <= n
        for group in self.groups.values():
            assert len(list(itertools.islice(self.rx.walk_group(group), n + 1))) <= n

    @invariant()
    def group_membership_matches_the_model(self):
        for group in self.groups.values():
            members = {m.id for m in self.rx.group_members(group)}
            assert members == {h for h, g in self.group_of.items() if g == group.id}

    @invariant()
    def no_next_joins_a_section_to_another_event(self):
        for edge in self.rx.edges(EdgeType.NEXT):
            source, target = self.rx.edge_endpoints(edge)
            assert isinstance(source, Section) == isinstance(target, Section)

    @invariant()
    def roadmaps_and_membership_match_the_model(self):
        for section in self.sections.values():
            following, previous = self.rx.get_next(section), self.rx.get_previous(section)
            assert (following.id if following else None) == self.section_next[section.id]
            assert (previous.id if previous else None) == self.section_prev[section.id]
            members = {m.id for m in self.rx.section_members(section)}
            assert members == {head for s, head in self.holds if s == section.id}
            if section.duration is not None and following is not None:
                assert self.rx.relative_onset(section, following) == section.duration

    @invariant()
    def no_section_holds_itself(self):
        """Checked by a traversal of its own, not by the method under test."""
        for section in self.sections.values():
            pending, visited = list(self.rx.section_members(section)), set()
            while pending:
                for node in self.rx.walk_line(pending.pop()):
                    assert node is not section
                    if isinstance(node, Section) and node.id not in visited:
                        visited.add(node.id)
                        pending.extend(self.rx.section_members(node))

    @invariant()
    def section_and_score_walks_match_the_model(self):
        n = self.rx._graph.num_nodes()
        for section in self.sections.values():
            walked = [e.id for e in itertools.islice(self.rx.walk_section(section), n + 1)]
            expected: set[UUID] = {section.id}
            for held in (head for s, head in self.holds if s == section.id):
                self._played(held, expected)
            assert len(walked) == len(set(walked)) and set(walked) == expected - {section.id}
        walked = [e.id for e in itertools.islice(self.rx.walk_score(self.score), n + 1)]
        expected = set()
        for head in self.scored:
            self._played(head, expected)
        assert len(walked) == len(set(walked)) and set(walked) == expected

    @invariant()
    def alignment_check_runs(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=Warning)
            conflicts = self.rx.check_alignment()
        assert all(edge.type is EdgeType.SIMULTANEOUS for edge in conflicts)


TestGraphModel = GraphModel.TestCase
# 25 steps per run keeps the default profile under two seconds; the number
# of runs still comes from the active profile (100, or 2,000 for thorough).
TestGraphModel.settings = settings(stateful_step_count=25)
