from __future__ import annotations

import copy
import itertools
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from openmusickit.errors import GraphError, OmkWarning, TemporalCompatibilityError
from openmusickit.graph import equivalence
from openmusickit.graph.edge import (
    Branch,
    Contains,
    EdgeType,
    Next,
    OmkEdge,
    Simultaneous,
    TimedEdge,
    TimingAnchor,
)
from openmusickit.graph.equivalence import GraphDiff
from openmusickit.graph.graph_adapter import GraphAdapter
from openmusickit.graph.rx_adapter import RustworkxAdapter
from openmusickit.objects.context_event import MeterEvent
from openmusickit.objects.division_event import DivisionEvent
from openmusickit.objects.lyrics import LyricSection, LyricSyllable, parse_lyrics
from openmusickit.objects.marking import Marked, Marking
from openmusickit.objects.note_event import NoteEvent
from openmusickit.objects.omk_object import OmkObject, SequentialEvent, Spanner, TonalObject
from openmusickit.objects.part import LineGroup, Part, StackGroup, Stint
from openmusickit.objects.score import Score
from openmusickit.objects.section import Section
from openmusickit.objects.sync_line import SyncLine, SyncPoint
from openmusickit.values.time.duration import Duration, Measurable, ZeroDuration
from openmusickit.values.tone.tone import Tone

if TYPE_CHECKING:
    from openmusickit.io.omk_json.vocabulary import Vocabulary

# What a STACKS_ABOVE edge may join (see `OmkGraph.add_stacked`).
Stackable = Part | LineGroup | SequentialEvent | SyncLine


@dataclass(kw_only=True, slots=True)
class GraphMeta:
    """Details about the graph as a container:
    a name for it, a description,
    and `info`, free-form storage for consumers of OMK that OMK itself never reads
    (as `OmkObject.meta` is for one object).

    A graph may hold one score, several,
    or fragments that are no score at all,
    so the metadata of a work (title, composer, opus) does not live here:
    it is on a `Score` node (`objects.score`),
    which names one connected component.

    >>> GraphMeta()
    GraphMeta(name=None, description=None, info={})
    >>> GraphMeta(name="sketches", info={"app": "demo"})
    GraphMeta(name='sketches', description=None, info={'app': 'demo'})
    """

    name: str | None = None
    description: str | None = None
    info: dict[str, Any] = field(default_factory=dict)


class OmkGraph:
    """A graph representation of music: objects (see `objects`) as nodes,
    related by typed edges (see `graph.edge`). See the `graph` package
    docstring for lines, branches, pins, groups, parts and stints.

    >>> from openmusickit.objects.note_event import NoteEvent
    >>> from openmusickit.systems.wsmn.temporal.symbols import quarter
    >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
    >>> graph = OmkGraph(GraphMeta())
    >>> c, d, e = (NoteEvent(tones={t}, duration=quarter) for t in (C, D, E))
    >>> graph.add_line([c, d, e])
    >>> [format(next(iter(n.tones))) for n in graph.walk_line(c)]
    ['C', 'D', 'E']
    >>> graph.relative_onset(c, e)
    MetricalDuration(1, 2)
    """

    def __init__(self, meta: GraphMeta, graph_engine: GraphAdapter | None = None):
        self._meta = meta
        self._graph = graph_engine if graph_engine is not None else RustworkxAdapter()

    @property
    def meta(self) -> GraphMeta:
        """The graph's own metadata (see `GraphMeta`); a work's is on its `Score`.

        >>> OmkGraph(GraphMeta(name="Sketches")).meta.name
        'Sketches'
        """
        return self._meta

    # Load and import

    @classmethod
    def from_json(
        cls,
        text: str,
        graph_engine: GraphAdapter | None = None,
        vocabularies: Iterable[Vocabulary] = (),
    ) -> OmkGraph:
        """Returns the graph an OMK JSON document holds, with its ids and metadata
        (see `io.omk_json`); `vocabularies` are any beyond the core and WSMN
        that the document requires.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> graph = OmkGraph(GraphMeta(name="Sketch"))
        >>> graph.add_node(NoteEvent(tones=set()))
        >>> again = OmkGraph.from_json(graph.export_to_json())
        >>> again.meta.name, [node.id for node in again.nodes()] == [node.id for node in graph.nodes()]
        ('Sketch', True)

        Raises
        ------
        OmkJsonError
            if `text` is not an OMK JSON document, or breaks the specification.
        """
        from openmusickit.io.omk_json.document import loads

        return loads(text, vocabularies, graph_engine)

    @classmethod
    def from_file(cls, f: Path, graph_engine: GraphAdapter | None = None) -> OmkGraph:
        """Returns an OmkGraph read from a file, by its suffix: `.musicxml`,
        `.xml` and `.mxl` through `io.musicxml.read`, and `.json` through
        `io.omk_json.read` (which keeps the document's graph metadata).

        Raises ValueError for a suffix no reader claims."""
        path = Path(f)
        if path.suffix.lower() == ".json":
            from openmusickit.io.omk_json.document import read

            return read(path, graph_engine=graph_engine)
        graph = cls(GraphMeta(), graph_engine)
        graph.import_file(path)
        return graph

    def import_json_graph(self, text: str, vocabularies: Iterable[Vocabulary] = ()) -> None:
        """Adds the nodes and edges of an OMK JSON document to this graph, with their ids.
        The document's graph metadata is not merged into this graph's.
        A document that cannot be read, or holds an id already on this graph,
        adds nothing.

        Raises
        ------
        OmkJsonError
            if `text` is not an OMK JSON document, or breaks the specification.
        GraphError
            if a node or edge of the document has an id already on this graph.
        """
        from openmusickit.io.omk_json.document import loads

        imported = loads(text, vocabularies)  # every rule checked on a graph of its own first
        edges = [(edge, *imported.edge_endpoints(edge)) for edge in imported.edges()]
        self._add_objects(list(imported.nodes()), edges)

    def import_file(self, f: Path) -> None:
        """Adds the contents of a file to the current graph, by its suffix
        (see `from_file`); a MusicXML file becomes a new Score on the graph,
        and a JSON document's nodes and edges are added with their ids
        (`import_json_graph`)."""
        path = Path(f)
        if path.suffix.lower() in (".musicxml", ".xml", ".mxl"):
            from openmusickit.io.musicxml.reader import read_into

            read_into(self, path)
        elif path.suffix.lower() == ".json":
            from openmusickit.io.omk_json.document import read

            imported = read(path)
            edges = [(edge, *imported.edge_endpoints(edge)) for edge in imported.edges()]
            self._add_objects(list(imported.nodes()), edges)
        else:
            raise ValueError(f"No reader for {path.suffix!r} files: {path}")

    def export_to_json(self, vocabularies: Iterable[Vocabulary] = ()) -> str:
        """The canonical OMK JSON document of this graph (see `io.omk_json`);
        `vocabularies` are any beyond the core and WSMN that its types need.

        >>> OmkGraph(GraphMeta()).export_to_json().splitlines()[:3]
        ['{', '  "edges": [],', '  "format": "omk-json",']

        Raises
        ------
        UnexportableError
            if the graph holds something no vocabulary can write.
        """
        from openmusickit.io.omk_json.document import dumps

        return dumps(self, vocabularies)

    def export_json_to_file(self, f: Path, vocabularies: Iterable[Vocabulary] = ()) -> None:
        """Writes `export_to_json` to a file, as UTF-8 with LF line endings.

        Raises
        ------
        UnexportableError
            as `export_to_json` does.
        """
        from openmusickit.io.omk_json.document import write

        write(self, f, vocabularies)

    def export_file(self, f: Path, score: Score | None = None) -> None:
        """Writes a file, by its suffix: `.musicxml`, `.xml` and `.mxl` through
        `io.musicxml.write`, which writes one Score (the graph's only one when
        `score` is None), and `.json` through `io.omk_json.write`,
        which writes the whole graph.

        Raises ValueError for a suffix no writer claims, or for a `score`
        given with `.json`; and `UnexportableError` when the format cannot
        write the graph (from `io.musicxml.write`, when there is no score)."""
        path = Path(f)
        if path.suffix.lower() in (".musicxml", ".xml", ".mxl"):
            from openmusickit.io.musicxml.writer import write

            write(self, path, score)
        elif path.suffix.lower() == ".json":
            if score is not None:
                raise ValueError("A JSON document holds the whole graph; `score` is for MusicXML.")
            self.export_json_to_file(path)
        else:
            raise ValueError(f"No writer for {path.suffix!r} files: {path}")

    def _add_objects(
        self, nodes: list[OmkObject], edges: list[tuple[OmkEdge, OmkObject, OmkObject]]
    ) -> None:
        """Adds nodes, and edges already built (with their ids) between them,
        as a reader builds them. Nothing is added if any id is already on the graph.

        Raises
        ------
        GraphError
            if an id is already on the graph, or an edge breaks a rule of the graph
            (which leaves the edges before it added).
        """
        existing = {node.id for node in self._graph.nodes()} | {
            edge.id for edge in self._graph.edges()
        }
        clashes = existing & ({node.id for node in nodes} | {edge.id for edge, _, _ in edges})
        if clashes:
            raise GraphError(f"These ids are already on the graph: {sorted(map(str, clashes))}.")
        for node in nodes:
            self._graph.add_node(node)
        for edge, source, target in edges:
            self._graph.add_edge(source, target, edge)

    # Basic Add, Connect, Remove

    def get_node(self, node_id: UUID | str) -> OmkObject | None:
        """Returns an OmkObj based on id. Returns None if no such object exists.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C
        >>> graph = OmkGraph(GraphMeta())
        >>> note = NoteEvent(tones={C})
        >>> graph.add_node(note)
        >>> graph.get_node(note.id) is note, graph.get_node(str(note.id)) is note
        (True, True)
        """
        return self._graph.get_node(str(node_id))

    def add_node(self, obj: OmkObject) -> None:
        """Adds node to the graph. If the node is already on the graph, does nothing.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C
        >>> graph = OmkGraph(GraphMeta())
        >>> note = NoteEvent(tones={C})
        >>> graph.add_node(note)
        >>> graph.add_node(note)  # a second add is a no-op
        >>> graph.get_node(note.id) is note
        True
        """
        self._graph.add_node(obj)

    def remove_node(self, obj: OmkObject) -> None:
        """Removes a node and all related edges from the graph.

        This does not automatically remove the object and edges from memory;
        if you retain a reference to the object and edges, they remain accessible
        until they are garbage collected.

        Removing an event from the middle of a line takes its NEXT edges with it:

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.remove_node(d)
        >>> graph.get_next(c) is None, list(graph.edges())
        (True, [])

        Raises an exception if the node does not exist."""
        self._graph.remove_node(obj)

    def get_edge(self, from_obj: OmkObject, to_obj: OmkObject, edge_type: EdgeType) -> OmkEdge:
        """Returns the edge of `edge_type` from `from_obj` to `to_obj`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> graph.get_edge(c, d, EdgeType.NEXT).type
        <EdgeType.NEXT: 'next'>
        >>> graph.get_edge(c, d, EdgeType.MARKS)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: No edge of type <EdgeType.MARKS: 'marks'> between ...

        Raises
        ------
        GraphError
            if there is no such edge.
        """
        return self._graph.get_edge(from_obj, to_obj, edge_type)

    def edges_between(
        self, from_obj: OmkObject, to_obj: OmkObject, edge_type: EdgeType | None = None
    ) -> Iterator[OmkEdge]:
        """Iterates over the edges from from_obj to to_obj, optionally filtered by edge_type.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> [edge.type for edge in graph.edges_between(c, d)]
        [<EdgeType.NEXT: 'next'>]
        >>> list(graph.edges_between(d, c))  # edges are directed
        []
        """
        return self._graph.edges_between(from_obj, to_obj, edge_type)

    def edges(self, edge_type: EdgeType | None = None) -> Iterator[OmkEdge]:
        """Iterates over all edges, optionally filtered by edge_type.

        >>> from openmusickit.objects.marking import Marking
        >>> from openmusickit.systems.wsmn.scoring.symbols import staccato
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.add_articulation(Marking(mark=staccato), c)
        >>> sorted(edge.type.name for edge in graph.edges())
        ['MARKS', 'NEXT', 'NEXT']
        >>> [edge.type.name for edge in graph.edges(EdgeType.MARKS)]
        ['MARKS']
        """
        return self._graph.edges(edge_type)

    def nodes(
        self,
        node_type: type[OmkObject] | None = None,
        predicate: Callable[[OmkObject], bool] | None = None,
    ) -> Iterator[OmkObject]:
        """Iterates over all nodes, optionally filtered by `node_type` and/or `predicate`,
        in no particular order.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d = (NoteEvent(tones={t}) for t in (C, D))
        >>> graph.add_line([c, d])
        >>> graph.add_stint(Part(name="Flute"), Stint(), c)
        >>> sorted(type(node).__name__ for node in graph.nodes())
        ['NoteEvent', 'NoteEvent', 'Part', 'Stint']
        >>> [part.name for part in graph.nodes(Part)]
        ['Flute']
        >>> [node is d for node in graph.nodes(NoteEvent, lambda n: D in n.tones)]
        [True]
        """
        return self._graph.nodes(node_type, predicate)

    def edge_endpoints(self, edge: OmkEdge) -> tuple[OmkObject, OmkObject]:
        """The source and target of `edge`, as a tuple.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d = (NoteEvent(tones={t}) for t in (C, D))
        >>> graph.add_line([c, d])
        >>> source, target = graph.edge_endpoints(graph.get_edge(c, d, EdgeType.NEXT))
        >>> source is c, target is d
        (True, True)

        Raises
        ------
        GraphError
            if `edge` is not on the graph.
        """
        return self._graph.get_edge_endpoints(edge)

    # Comparison

    def is_equivalent(self, other: OmkGraph) -> bool:
        """Whether `other` holds the same music as this graph: its nodes pair
        off one to one with equal nodes here (`==`, so ids and `meta` aside),
        joined by equal edges. `GraphMeta` is not compared, and the graphs
        may sit on different adapters. See `graph.equivalence` for how.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph, rebuilt = OmkGraph(GraphMeta()), OmkGraph(GraphMeta(name="copy"))
        >>> graph.add_line([NoteEvent(tones={C}), NoteEvent(tones={D})])
        >>> rebuilt.add_line([NoteEvent(tones={C}), NoteEvent(tones={D})])
        >>> graph.is_equivalent(rebuilt)
        True
        >>> rebuilt.add_line([NoteEvent(tones={E})])
        >>> graph.is_equivalent(rebuilt)
        False
        """
        return equivalence.correspondence(self, other) is not None

    def correspondence(self, other: OmkGraph) -> dict[UUID, UUID] | None:
        """The id of each node here paired with the id of its counterpart in
        `other`, or None if the graphs are not equivalent (`is_equivalent`).
        Where the music repeats itself, several pairings may do, and this is
        one of them.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> c, d, c2, d2 = (NoteEvent(tones={t}) for t in (C, D, C, D))
        >>> graph, rebuilt = OmkGraph(GraphMeta()), OmkGraph(GraphMeta())
        >>> graph.add_line([c, d])
        >>> rebuilt.add_line([c2, d2])
        >>> graph.correspondence(rebuilt) == {c.id: c2.id, d.id: d2.id}
        True
        """
        return equivalence.correspondence(self, other)

    def diff(self, other: OmkGraph) -> GraphDiff:
        """What changes from this graph to `other`, counted by content: the
        nodes, and the edges (with their ends), that one has more of than the
        other. See `GraphDiff`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> graph, rebuilt = OmkGraph(GraphMeta()), OmkGraph(GraphMeta())
        >>> graph.add_node(NoteEvent(tones={C}))
        >>> rebuilt.add_node(NoteEvent(tones={D}))
        >>> print(graph.diff(rebuilt))
        - NoteEvent(tones=[TonalVector((0, 0))], duration=None)
        + NoteEvent(tones=[TonalVector((1, 2))], duration=None)
        >>> print(graph.diff(graph))
        no differences
        """
        return equivalence.diff(self, other)

    def add_edge(self, from_obj: OmkObject, to_obj: OmkObject, edge_type: EdgeType) -> None:
        """Adds a plain edge of `edge_type`; the semantic methods (`add_next`,
        `add_branch`, `add_articulation`, ...) build on this and are usually
        what a caller wants.

        >>> from openmusickit.objects.marking import Marking
        >>> from openmusickit.systems.wsmn.scoring.symbols import staccato
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> dot = Marking(mark=staccato)
        >>> graph.add_line([c, d])
        >>> graph.add_node(dot)
        >>> graph.add_edge(dot, c, EdgeType.MARKS)
        >>> graph.get_edge(dot, c, EdgeType.MARKS).type
        <EdgeType.MARKS: 'marks'>
        >>> graph.add_edge(dot, c, EdgeType.MARKS)  # one edge of a type between two nodes
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: An edge of type <EdgeType.MARKS: 'marks'> already exists ...

        Raises
        ------
        GraphError
            if an edge of that type already exists between the two nodes,
            or if a NEXT edge would give a node a second NEXT in or out.
        """
        edge = OmkEdge(type=edge_type)
        self._graph.add_edge(from_obj, to_obj, edge)

    def remove_edge(self, edge: OmkEdge) -> OmkEdge:
        """Removes an edge, found with `get_edge` or by iterating `edges`,
        and returns it, so an undo has what it removed (its type,
        displacement and metadata) to hand.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> removed = graph.remove_edge(graph.get_edge(c, d, EdgeType.NEXT))
        >>> removed, graph.get_next(c) is None, graph.get_previous(d) is None
        (Next(next, origin=asserted), True, True)
        """
        self._graph.remove_edge(edge)
        return edge

    # Sequential Data

    def add_next(self, current: SequentialEvent, following: SequentialEvent) -> None:
        """Places a SequentialEvent after another SequentialEvent.

        Current node must be on the graph before adding a next node.
        Next node can be on the graph or not.

        A line is a chain: an event has at most one NEXT out and one NEXT in.
        Music that runs alongside a line goes on a line of its own, joined to
        this one by `add_branch` or `add_simultaneous`.
        Sections are put in play order the same way (a roadmap),
        but NEXT never joins a `Section` to any other event:
        a roadmap holds only Sections, and a line of other events holds none.
        Nor may a NEXT make a section hold itself
        (a movement whose roadmap leads back into the movement);
        a roadmap that loops is allowed.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.section import Section
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> graph.add_next(c, e)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Source NoteEvent(...) already has an outgoing edge of type NEXT.
        >>> graph.add_next(e, d)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Target NoteEvent(...) already has an incoming edge of type NEXT.
        >>> graph.add_next(d, Section(kind="refrain"))
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: NEXT cannot join NoteEvent(...) to Section(...): ...

        Raises
        ------
        GraphError
            if either event already has a NEXT on that side,
            if one of the two is a Section and the other is not,
            or if the NEXT would make a section hold itself.
        """
        self._refuse_mixed_next(current, following)
        if isinstance(current, Section) and self.get_node(following.id) is not None:
            for node in self._walk_held(following, set()):
                if isinstance(node, Section) and any(
                    event is current for event in self.walk_section(node)
                ):
                    raise GraphError(
                        f"A NEXT from {current!r} to {following!r} would make {node!r} hold itself."
                    )
        self.add_node(following)
        self._graph.add_edge(current, following, Next())

    @staticmethod
    def _refuse_mixed_next(current: SequentialEvent, following: SequentialEvent) -> None:
        if isinstance(current, Section) is not isinstance(following, Section):
            raise GraphError(
                f"NEXT cannot join {current!r} to {following!r}: "
                "a roadmap holds only Sections, and a line of other events holds none."
            )

    def get_next(self, current: SequentialEvent) -> SequentialEvent | None:
        """The event that follows `current` in its line, or None at the end of the line.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.get_next(c) is d, graph.get_next(e) is None
        (True, True)
        """
        return self._graph.get_next(current)

    def get_previous(self, current: SequentialEvent) -> SequentialEvent | None:
        """The event before `current` in its line, or None at the head of the line.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.get_previous(d) is c, graph.get_previous(c) is None
        (True, True)
        """
        return self._graph.get_previous(current)

    def insert_event(
        self, event: SequentialEvent, prev: SequentialEvent, following: SequentialEvent
    ) -> None:
        """Insert a SequentialEvent between two SequentialEvents.

        It makes no difference if the inserted object was already part of the graph.
        If `add_next` refuses either join, the line is left as it was.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, e])
        >>> graph.insert_event(d, c, e)
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(c)]
        ['C', 'D', 'E']

        Raises
        ------
        GraphError
            if `prev` is not directly followed by `following`,
            or if `add_next` refuses a join.
        """
        self._insert_chain(prev, [event], following)

    def add_line(self, line: list[SequentialEvent]) -> None:
        """Create a new linear subgraph from a list of objects.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(c)]
        ['C', 'D', 'E']
        >>> graph.get_previous(c) is None, graph.get_next(e) is None
        (True, True)
        """
        for current, following in itertools.pairwise(line):
            self._refuse_mixed_next(current, following)
        prev = None
        for obj in line:
            if prev is not None:
                self.add_next(prev, obj)
            else:
                self.add_node(obj)
            prev = obj

    def insert_line_from_list(
        self, line: list[SequentialEvent], prev: SequentialEvent, following: SequentialEvent
    ) -> None:
        """Create a new linear subgraph from a list of objects and insert it between prev and next.
        If `add_next` refuses any join, the line is left as it was.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, f = (NoteEvent(tones={t}) for t in (C, D, E, F))
        >>> graph.add_line([c, f])
        >>> graph.insert_line_from_list([d, e], c, f)
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(c)]
        ['C', 'D', 'E', 'F']

        Raises
        ------
        GraphError
            if `prev` is not directly followed by `following`,
            or if `add_next` refuses a join.
        """
        self._insert_chain(prev, line, following)

    def _insert_chain(
        self, prev: SequentialEvent, chain: list[SequentialEvent], following: SequentialEvent
    ) -> None:
        """Puts `chain` between `prev` and `following` in place of the NEXT that joins them.
        If any join is refused, takes back what was added, puts the NEXT back, and raises."""
        edge = self.get_edge(prev, following, EdgeType.NEXT)
        joins = list(itertools.pairwise([prev, *chain, following]))
        for current, after in joins:
            self._refuse_mixed_next(current, after)
        on_graph = {event.id for event in chain if self.get_node(event.id) is not None}
        joined = {(a.id, b.id) for a, b in joins if a.id in on_graph and self.get_next(a) is b}
        self.remove_edge(edge)
        try:
            for current, after in joins:
                self.add_next(current, after)
        except GraphError:
            for current, after in joins:
                added = (current.id, after.id) not in joined
                if (
                    added
                    and self.get_node(current.id) is not None
                    and self.get_next(current) is after
                ):
                    self.remove_edge(self.get_edge(current, after, EdgeType.NEXT))
            for event in chain:
                if event.id not in on_graph and self.get_node(event.id) is not None:
                    self.remove_node(event)
            self._graph.add_edge(prev, following, edge)
            raise

    def walk_line(
        self, start: SequentialEvent, end: SequentialEvent | None = None
    ) -> Iterator[SequentialEvent]:
        """Yields the events from `start` to `end` (inclusive) along NEXT edges;
        `end=None` runs to the end of the line. Never leaves the line, and
        yields each event once: a cyclic line (a gamelan cycle, whose last
        event is followed by its first) comes out as one pass from `start`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(d)]
        ['D', 'E']
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(c, d)]
        ['C', 'D']
        >>> list(graph.walk_line(e, c))
        Traceback (most recent call last):
        ...
        ValueError: NoteEvent(...) was not reached: the line starting at NoteEvent(...) ended first.
        >>> graph.add_next(e, c)  # close the cycle
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(d)]
        ['D', 'E', 'C']

        Raises ValueError if the line ends, or comes back round to an event
        already yielded, before `end` is reached.
        """
        seen: set[UUID] = set()
        for obj in self._follow_next(start):
            if obj.id in seen:
                break
            seen.add(obj.id)
            yield obj
            if obj is end:
                return
        if end is not None:
            raise ValueError(
                f"{end!r} was not reached: the line starting at {start!r} ended first."
            )

    def _follow_next(self, start: SequentialEvent) -> Iterator[SequentialEvent]:
        """Yields `start` and then each NEXT successor for as long as there is
        one. On a cyclic line this never stops: `walk_line` bounds it to one
        pass over the events, and a walker that means to go round (a
        realization playing a cycle continuously, or a counted number of
        times) bounds it its own way.
        """
        obj: SequentialEvent | None = start
        while obj is not None:
            yield obj
            obj = self.get_next(obj)

    def walk_span(
        self, start: SequentialEvent, end: SequentialEvent | None = None
    ) -> Iterator[SequentialEvent]:
        """Yields the events from `start` to `end` (inclusive) along NEXT edges,
        and, after each, the whole of every line branched from it: everything
        the performer of this line does over that stretch. Pinned lines
        (`add_simultaneous`) are never entered. Each event is yielded once,
        however the lines cycle or branch back into each other.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, A, B
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, a, b = (NoteEvent(tones={t}) for t in (C, D, E, A, B))
        >>> graph.add_line([c, d, e])
        >>> graph.add_line([a, b])
        >>> graph.add_branch(d, a)                  # a second voice under d-e
        >>> [format(next(iter(n.tones))) for n in graph.walk_span(c)]
        ['C', 'D', 'A', 'B', 'E']
        >>> [format(next(iter(n.tones))) for n in graph.walk_line(c)]
        ['C', 'D', 'E']
        """
        yield from self._walk_span(start, end, set())

    def _walk_span(
        self, start: SequentialEvent, end: SequentialEvent | None, seen: set[UUID]
    ) -> Iterator[SequentialEvent]:
        """`walk_span` with the events already yielded, shared down the
        recursion, so a head branched from its own tree is entered once."""
        for event in self.walk_line(start, end):
            if event.id in seen:
                return
            seen.add(event.id)
            yield event
            for head in self.branches_from(event):
                yield from self._walk_span(head, None, seen)

    def transform_tones(
        self,
        start: SequentialEvent,
        end: SequentialEvent | None,
        operation: Callable[..., Tone],
        *args,
        **kwargs,
    ) -> None:
        """Applies `operation` to the tonal content of every TonalObject from
        `start` to `end` (inclusive), over the span (`walk_span`): along NEXT
        edges and into every line branched from them, never into a pinned
        line. `end=None` runs to the end of the line. Objects without tonal
        content are passed over.

        Raises ValueError if the line ends before `end` is reached.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.chord_event import ChordEvent
        >>> from openmusickit.objects.context_event import ModalContextEvent
        >>> from openmusickit.systems.wsmn.tonal.key import Key
        >>> from openmusickit.systems.wsmn.tonal.tonal_vector import TonalVector
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, E, G, Gx, B, maj, M3, Major
        >>> key, note, chord = (ModalContextEvent(modal_context=Key.of(C, Major)),
        ...                     NoteEvent(tones={C, E, G}), ChordEvent(chord=C(maj)))
        >>> graph = OmkGraph(GraphMeta())
        >>> graph.add_line([key, note, chord])
        >>> graph.transform_tones(key, chord, TonalVector.transpose, M3)
        >>> key.modal_context.name, note.tones == {E, Gx, B}, str(chord.chord)
        ('E Major', True, 'E')
        """
        for obj in self.walk_span(start, end):
            if isinstance(obj, TonalObject):
                obj.transform_tones(operation, *args, **kwargs)

    # Divisions

    def remove_derivable_divisions(self, head: SequentialEvent) -> list[DivisionEvent]:
        """Removes from the line starting at `head` every division that the
        meter in force would put back, and returns them in line order.

        A division is derivable when it falls exactly one meter after the
        previous boundary (the previous division, or the head), has no
        `shape`, carries nothing (no mark, annotation or spanner end), and
        is not the last event of the line. A pickup arrives early, so it
        stays and the count restarts from it; a split bar, a repeat, a
        double or final bar, a bar line with a fermata, and every division
        of a line with no meter stay too. Pins to a removed division move
        to the event after it, which starts at the same instant.
        Past an event of unknown duration nothing can be judged, so the
        rest of the line is left as it is.

        `insert_event` puts a returned division back where it was.

        >>> from openmusickit.objects.context_event import MeterEvent
        >>> from openmusickit.objects.division_event import DivisionEvent
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.scoring.symbols import final_bar
        >>> from openmusickit.systems.wsmn.temporal.symbols import four_four, quarter
        >>> from openmusickit.systems.wsmn.tonal.symbols import C
        >>> graph = OmkGraph(GraphMeta())
        >>> meter = MeterEvent(meter=four_four)
        >>> notes = [NoteEvent(tones={C}, duration=quarter) for _ in range(9)]
        >>> pickup, bar, end = DivisionEvent(), DivisionEvent(), DivisionEvent(shape=final_bar)
        >>> graph.add_line([meter, notes[0], pickup, *notes[1:5], bar, *notes[5:], end])
        >>> removed = graph.remove_derivable_divisions(meter)
        >>> removed[0] is bar, len(removed)
        (True, 1)
        >>> [n is pickup or n is end for n in graph.walk_line(meter) if isinstance(n, DivisionEvent)]
        [True, True]
        """
        events = list(self.walk_line(head))
        meter = None
        position = boundary = Fraction(0)
        removed: list[DivisionEvent] = []
        for index, event in enumerate(events):
            if isinstance(event, MeterEvent):
                meter = event.meter if isinstance(event.meter, Measurable) else None
            if isinstance(event, DivisionEvent):
                if (
                    meter is not None
                    and event.shape is None
                    and index + 1 < len(events)
                    and position - boundary == meter.rational_length
                    and not self._carries_anything(event)
                ):
                    removed.append(event)
                boundary = position
            duration = event.duration
            if not isinstance(duration, Measurable):
                break
            position += duration.rational_length
        for division in removed:
            self._move_pins(division, self.get_next(division))
            following = self.get_next(division)
            previous = self.get_previous(division)
            self.remove_node(division)
            if previous is not None and following is not None:
                self.add_next(previous, following)
        return removed

    def _carries_anything(self, node: OmkObject) -> bool:
        """Whether a mark, annotation or spanner end is attached to `node`."""
        return any(True for _ in self._attachers(node))

    def _move_pins(self, node: OmkObject, target: OmkObject) -> None:
        """Re-pins everything pinned to `node`, either way round, to `target`,
        with the same displacement. `node` has zero duration, so its onset
        and offset are one instant, which is `target`'s onset: a pin from
        `node` anchored at its offset is anchored at `target`'s onset."""
        for edge in list(self._graph.out_edges(node, EdgeType.SIMULTANEOUS)):
            other = self._graph.get_target_of_edge(edge)
            self.remove_edge(edge)
            moved = Simultaneous(displacement=edge.displacement, origin=edge.origin)
            moved.meta.update(edge.meta)
            self._graph.add_edge(target, other, moved)
        for edge in list(self._graph.in_edges(node, EdgeType.SIMULTANEOUS)):
            other = self._graph.get_source_of_edge(edge)
            self.remove_edge(edge)
            moved = Simultaneous(
                anchor=edge.anchor, displacement=edge.displacement, origin=edge.origin
            )
            moved.meta.update(edge.meta)
            self._graph.add_edge(other, target, moved)

    # Compound lines: branches (same performer), pins (independent lines), timing

    def add_branch(
        self,
        parent: SequentialEvent,
        head: SequentialEvent,
        anchor: TimingAnchor = TimingAnchor.ONSET,
        displacement: Duration | None = None,
    ) -> None:
        """Hangs the line starting at `head` off `parent`: the same performer
        does both. The child starts at the `anchor` of `parent` (its onset by
        default; its offset for a voice that begins after this event) plus the
        signed `displacement`.

        A branch is a second voice within one instrument's line: a
        one-measure second voice is a short line branched from the event it
        starts under; a voice that runs the whole piece is branched head from
        head. Either way it just ends when it ends; there is no join. Lines
        that are their own things done together (the pianist's hands, the
        drums of a kit) are not branches but the lines of a `LineGroup`.

        `parent` must be on the graph; `head` may or may not be. `head` must be
        the head of a line (no NEXT in), not already branched, not a line of a
        group, a score or a section, and not the start of a Stint (whoever
        performs the parent performs the branch).
        Neither may be a `Section`:
        a section is held by another with `add_to_section`, not branched.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, half
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, A, B
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}, duration=half) for t in (C, D, E))
        >>> a, b = (NoteEvent(tones={t}, duration=quarter) for t in (A, B))
        >>> graph.add_line([c, d, e])
        >>> graph.add_line([a, b])
        >>> graph.add_branch(c, a, anchor=TimingAnchor.OFFSET)   # a-b fills the time of d
        >>> graph.relative_onset(c, b)
        MetricalDuration(1, 2, dots=1)
        >>> graph.relative_onset(b, e)
        MetricalDuration(1, 4)
        >>> graph.add_branch(d, b)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: NoteEvent(...) is not the head of a line.

        Raises
        ------
        GraphError
            if either is a Section, or if `head` is not the head of a line,
            is already branched, is a line of a group, a score or a section,
            or is the start of a Stint.
        """
        if isinstance(parent, Section) or isinstance(head, Section):
            raise GraphError(
                f"A branch cannot join {parent!r} to {head!r}: a branch is a second voice "
                "in a line of events, and a Section is held by another with add_to_section."
            )
        self.add_node(head)
        if self.get_previous(head) is not None:
            raise GraphError(f"{head!r} is not the head of a line.")
        if any(self._graph.in_edges(head, EdgeType.BRANCHES)):
            raise GraphError(f"{head!r} is already branched from another line.")
        if any(self._graph.in_edges(head, EdgeType.CONTAINS)):
            raise GraphError(
                f"{head!r} is a line of a group, a score or a section; "
                "a branch belongs to its parent's line."
            )
        if any(self._graph.predecessors(head, Stint, EdgeType.STARTS_AT)):
            raise GraphError(
                f"A Stint starts at {head!r}; a branched line is performed by "
                "whoever performs its parent."
            )
        self._graph.add_edge(parent, head, Branch(anchor=anchor, displacement=displacement))

    def branches_from(self, event: SequentialEvent) -> Iterator[SequentialEvent]:
        """The heads of the lines branched from `event`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, A
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, a = (NoteEvent(tones={t}) for t in (C, D, A))
        >>> graph.add_line([c, d])
        >>> graph.add_branch(d, a)
        >>> list(graph.branches_from(d)) == [a], list(graph.branches_from(c))
        (True, [])
        """
        return self._graph.successors(event, SequentialEvent, EdgeType.BRANCHES)

    def add_simultaneous(
        self,
        event: SequentialEvent,
        other: SequentialEvent | SyncPoint,
        anchor: TimingAnchor = TimingAnchor.ONSET,
        displacement: Duration | None = None,
    ) -> None:
        """Pins `other` to `event`: it starts at the `anchor` of `event` plus
        the signed `displacement`. The two lines stay independent; nothing is
        said about who performs either, and span walks never cross a pin.

        This is how incomplete music is joined without a score origin: a
        three-bar chord line pinned to bar 1 of a melody, a countermelody
        pinned under a held note with a displacement.

        `event` must be on the graph; `other` may or may not be.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.chord_event import ChordEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, whole
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F, maj
        >>> graph = OmkGraph(GraphMeta())
        >>> melody = [NoteEvent(tones={t}, duration=quarter) for t in (C, D, E, F)]
        >>> chords = [ChordEvent(chord=C(maj), duration=whole), ChordEvent(chord=F(maj), duration=whole)]
        >>> graph.add_line(melody)
        >>> graph.add_line(chords)
        >>> graph.add_simultaneous(melody[1], chords[0], displacement=-quarter)  # chords start with the melody
        >>> graph.relative_onset(melody[0], chords[1])
        MetricalDuration(1, 1)
        >>> [n is melody[0] for n in graph.walk_span(chords[0])]     # pins are not entered
        [False, False]
        """
        self.add_node(other)
        self._graph.add_edge(event, other, Simultaneous(anchor=anchor, displacement=displacement))

    def relative_onset(self, reference: OmkObject, event: OmkObject) -> Duration:
        """How long after the onset of `reference` the onset of `event` falls
        (negative if before), found by following NEXT edges through event
        durations, and branches, pins and groups through their anchors and
        displacements.

        There is no score origin; a position only ever means "relative to".
        Either end may be any node of the timing graph, not only an event: a
        `LineGroup` and a `SyncLine` are origins, and a `SyncPoint` is an
        instant on one.
        An event with `duration=None` is opaque: nothing is known about what
        follows it or hangs from its offset. Where pins disagree with the
        lines' own durations, the first path found wins; see `check_alignment`.
        A sync line is met but not crossed, so a distance through the music is
        never answered in the timeline's units (`sync_event`).

        Raises GraphError if no timing path connects the two events.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, half
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}, duration=quarter) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.relative_onset(c, e), graph.relative_onset(e, c), graph.relative_onset(c, c)
        (MetricalDuration(1, 2), MetricalDuration(-1, 2), ZeroDuration())
        >>> d.duration = None
        >>> graph.relative_onset(c, e)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: No timing path connects NoteEvent(...) to NoteEvent(...).
        """
        offset = self._relative_onset(reference, event, ignoring=None)
        if offset is None:
            raise GraphError(f"No timing path connects {reference!r} to {event!r}.")
        return offset

    def onsets(self, reference: OmkObject) -> dict[UUID, Duration]:
        """The onset of every node a timing walk reaches from `reference`,
        keyed by node id: how long after the onset of `reference` each one
        starts (negative if before), the reference itself at `ZeroDuration()`.

        The walk is the one behind `relative_onset`, run to exhaustion: NEXT
        edges through known durations; branches, pins and groups through
        their anchors and displacements; a sync line met but not crossed.
        A node that is not in the result has no known timing relation to the
        reference: it lies beyond an event of unknown duration, or in an
        unrelated part of the graph, or at a distance measured in another
        temporal system.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}, duration=quarter) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> onsets = graph.onsets(d)
        >>> onsets[c.id], onsets[d.id], onsets[e.id]
        (MetricalDuration(-1, 4), ZeroDuration(), MetricalDuration(1, 4))
        >>> d.duration = None
        >>> [node.id in graph.onsets(c) for node in (c, d, e)]  # e lies beyond the unknown duration
        [True, True, False]

        Raises
        ------
        GraphError
            if `reference` is not on the graph.
        """
        offsets: dict[UUID, Duration] = {reference.id: ZeroDuration()}
        queue: deque[tuple[OmkObject, EdgeType | None]] = deque([(reference, None)])
        while queue:
            node, arrived_by = queue.popleft()
            for neighbour, delta, by in self._timing_neighbours(node, None, arrived_by):
                if neighbour.id in offsets:
                    continue
                try:
                    offsets[neighbour.id] = offsets[node.id] + delta
                except TemporalCompatibilityError:
                    continue  # a distance in another system says nothing in the reference's units
                queue.append((neighbour, by))
        return offsets

    def _relative_onset(
        self, reference: OmkObject, event: OmkObject, ignoring: OmkEdge | None
    ) -> Duration | None:
        """Breadth-first search of the timing graph from `reference`, skipping
        the edge `ignoring`; None if `event` is not reached.

        Each node is queued with the type of edge the walk arrived by, which is
        what lets `_timing_neighbours` refuse to continue through a sync point.
        The first arrival at a node wins, as it does wherever pins disagree."""
        offsets: dict[UUID, Duration] = {reference.id: ZeroDuration()}
        queue: deque[tuple[OmkObject, EdgeType | None]] = deque([(reference, None)])
        while queue:
            node, arrived_by = queue.popleft()
            if node is event:
                return offsets[node.id]
            for neighbour, delta, by in self._timing_neighbours(node, ignoring, arrived_by):
                if neighbour.id in offsets:
                    continue
                offsets[neighbour.id] = offsets[node.id] + delta
                queue.append((neighbour, by))
        return None

    def _timing_neighbours(
        self, node: OmkObject, ignoring: OmkEdge | None, arrived_by: EdgeType | None
    ) -> Iterator[tuple[OmkObject, Duration, EdgeType]]:
        """Every node whose onset is a known distance from the onset of
        `node`, with that distance and the type of edge it is reached by: the
        next and previous events in the line, and the far ends of branches,
        pins and group memberships in either direction. A `LineGroup` is a
        node of the timing graph too: its origin is where its lines are
        measured from. A `Score`'s CONTAINS edges are plain, not timed, and
        are passed over: a score is not a timing origin.

        A `SyncLine` is a timing origin as well, but its points carry their
        offsets themselves rather than on the edge, and a sync node offers
        either its own line or the events pinned to it, never both in one
        path. So a sync line relates its own points to each other, and relates
        an event to the point it is pinned to, but is never a route from one
        musical line to another: those keep their own temporal system, and the
        answer never silently changes units. `arrived_by` is what enforces
        that, in both directions."""
        on_sync_line = isinstance(node, (SyncLine, SyncPoint))
        if isinstance(node, SequentialEvent):
            following = self.get_next(node)
            if following is not None and node.duration is not None:
                yield following, node.duration, EdgeType.NEXT
            previous = self.get_previous(node)
            if previous is not None and previous.duration is not None:
                yield previous, -previous.duration, EdgeType.NEXT
        for edge_type in (EdgeType.BRANCHES, EdgeType.SIMULTANEOUS, EdgeType.CONTAINS):
            if (
                edge_type is EdgeType.SIMULTANEOUS
                and on_sync_line
                and arrived_by is EdgeType.CONTAINS
            ):
                continue  # reached from the sync line: the pins on its points are not offered
            for edge in self._graph.out_edges(node, edge_type):
                if edge is ignoring or not isinstance(edge, TimedEdge):
                    continue
                delta = self._timed_delta(edge, node)
                if delta is not None:
                    yield self._graph.get_target_of_edge(edge), delta, edge_type
            for edge in self._graph.in_edges(node, edge_type):
                if edge is ignoring or not isinstance(edge, TimedEdge):
                    continue
                source = self._graph.get_source_of_edge(edge)
                delta = self._timed_delta(edge, source)
                if delta is not None:
                    yield source, -delta, edge_type
        if arrived_by is EdgeType.SIMULTANEOUS:
            return  # reached by a pin: the sync line beyond the point is not offered
        if isinstance(node, SyncLine):
            for point in self.sync_points(node):
                yield point, point.offset, EdgeType.CONTAINS
        elif isinstance(node, SyncPoint):
            line = self.sync_line_of(node)
            if line is not None:
                yield line, -node.offset, EdgeType.CONTAINS

    @staticmethod
    def _timed_delta(edge: TimedEdge, source: OmkObject) -> Duration | None:
        """How long after the onset of `source` the target of `edge` starts;
        None if the edge hangs from the offset of an event of unknown duration."""
        delta = edge.displacement if edge.displacement is not None else ZeroDuration()
        if edge.anchor is TimingAnchor.OFFSET:
            if not isinstance(source, SequentialEvent) or source.duration is None:
                return None
            delta = source.duration + delta
        return delta

    def check_alignment(self) -> list[Simultaneous]:
        """Checks every pin against the rest of the timing graph.

        Branches and groups alone keep timing a tree, always consistent. Pins
        make it a graph: a pin between two lines of one group, or two pins
        between the same lines, can disagree with the lines' own durations. That is a musical fact to report, not an error: each
        pin whose claim differs from the offset found by another path is
        returned, with an `OmkWarning`. A pin with no other path is unchecked.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, whole
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, A, B
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}, duration=quarter) for t in (C, D, E))
        >>> a, b = (NoteEvent(tones={t}, duration=whole) for t in (A, B))
        >>> graph.add_line([c, d, e])
        >>> graph.add_line([a, b])
        >>> graph.add_simultaneous(c, a)
        >>> graph.add_simultaneous(e, b)         # but b is a whole after a, e only a half after c
        >>> import warnings
        >>> with warnings.catch_warnings(record=True) as caught:
        ...     warnings.simplefilter("always")
        ...     conflicts = graph.check_alignment()
        >>> len(conflicts), str(caught[1].message)
        (2, 'NoteEvent(tones=[TonalVector((6, 11))], duration=MetricalDuration(1, 1)) is pinned ZeroDuration() after NoteEvent(tones=[TonalVector((2, 4))], duration=MetricalDuration(1, 4)), but lies MetricalDuration(1, 2) after it by another path.')
        """
        conflicts: list[Simultaneous] = []
        for edge in self._graph.edges(EdgeType.SIMULTANEOUS):
            source, target = self._graph.get_edge_endpoints(edge)
            claimed = self._timed_delta(edge, source)
            if claimed is None:
                continue
            found = self._relative_onset(source, target, ignoring=edge)
            if found is None or found == claimed:
                continue
            warnings.warn(
                f"{target!r} is pinned {claimed!r} after {source!r}, "
                f"but lies {found!r} after it by another path.",
                OmkWarning,
                stacklevel=2,
            )
            conflicts.append(edge)
        return conflicts

    # Groups: lines that belong together, measured from one origin

    def add_group(self, group: LineGroup, heads: Iterable[SequentialEvent] = ()) -> None:
        """Puts `group` on the graph holding the lines that start at `heads`,
        each starting at the group's origin (`add_to_group` places a line
        later than that).

        The hands of a pianist, the drums of a kit, the three instruments of
        one percussionist: lines that are their own things done together.
        Nothing is said about who plays them; a Part points at the group
        (`add_performs`) or at a line (`add_stint`).

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, half
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F, G, A
        >>> graph = OmkGraph(GraphMeta())
        >>> rh = [NoteEvent(tones={t}, duration=quarter) for t in (C, D, E, F)]
        >>> lh = [NoteEvent(tones={t}, duration=half) for t in (G, A)]
        >>> graph.add_line(rh)
        >>> graph.add_line(lh)
        >>> piano = LineGroup(name="Piano")
        >>> graph.add_group(piano, [rh[0], lh[0]])
        >>> graph.relative_onset(rh[0], lh[1]), graph.relative_onset(lh[1], rh[3])
        (MetricalDuration(1, 2), MetricalDuration(1, 4))
        >>> sorted(format(next(iter(n.tones))) for n in graph.walk_group(piano))
        ['A', 'C', 'D', 'E', 'F', 'G']
        """
        self.add_node(group)
        for head in heads:
            self.add_to_group(group, head)

    def add_to_group(
        self, group: LineGroup, head: SequentialEvent, displacement: Duration | None = None
    ) -> None:
        """Adds the line starting at `head` to `group`, starting `displacement`
        after the group's origin (at the origin if None).

        `head` must be the head of a line (no NEXT in) and not branched: a
        branched line belongs to its parent's line, which is in the group
        through its own head.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.temporal.symbols import quarter, half
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F, G, A
        >>> graph = OmkGraph(GraphMeta())
        >>> tune = [NoteEvent(tones={t}, duration=quarter) for t in (C, D, E, F)]
        >>> late = [NoteEvent(tones={t}, duration=quarter) for t in (G, A)]
        >>> graph.add_line(tune)
        >>> graph.add_line(late)
        >>> duet = LineGroup()
        >>> graph.add_group(duet, [tune[0]])
        >>> graph.add_to_group(duet, late[0], displacement=half)   # enters two beats in
        >>> graph.relative_onset(tune[0], late[1])
        MetricalDuration(1, 2, dots=1)
        >>> graph.add_to_group(duet, tune[1])
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: NoteEvent(...) is not the head of a line.

        Raises
        ------
        GraphError
            if `head` is not the head of a line, is branched, or is already in `group`.
        """
        self.add_node(group)
        self.add_node(head)
        if self.get_previous(head) is not None:
            raise GraphError(f"{head!r} is not the head of a line.")
        if any(self._graph.in_edges(head, EdgeType.BRANCHES)):
            raise GraphError(
                f"{head!r} is branched from another line; it is in the group through its parent."
            )
        self._graph.add_edge(group, head, Contains(displacement=displacement))

    def group_members(self, group: LineGroup) -> Iterator[SequentialEvent]:
        """The heads of the lines in `group`, in no particular order.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d = (NoteEvent(tones={t}) for t in (C, D))
        >>> group = LineGroup()
        >>> graph.add_group(group, [c, d])
        >>> sorted(format(next(iter(n.tones))) for n in graph.group_members(group))
        ['C', 'D']
        """
        return self._graph.successors(group, SequentialEvent, EdgeType.CONTAINS)

    def groups_of(self, head: SequentialEvent) -> Iterator[LineGroup]:
        """The groups whose lines start at `head`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d = (NoteEvent(tones={t}) for t in (C, D))
        >>> graph.add_line([c, d])
        >>> group = LineGroup(name="Duo")
        >>> graph.add_group(group, [c])
        >>> list(graph.groups_of(c)) == [group], list(graph.groups_of(d))
        (True, [])
        """
        return self._graph.predecessors(head, LineGroup, EdgeType.CONTAINS)

    def walk_group(self, group: LineGroup) -> Iterator[SequentialEvent]:
        """Every event of every line in `group`, line by line (the lines in
        no particular order): `walk_span` from each head, so second voices
        come along and pins are not entered.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, f = (NoteEvent(tones={t}) for t in (C, D, E, F))
        >>> graph.add_line([c, d])
        >>> graph.add_line([e, f])
        >>> group = LineGroup()
        >>> graph.add_group(group, [c, e])
        >>> sorted(format(next(iter(n.tones))) for n in graph.walk_group(group))
        ['C', 'D', 'E', 'F']
        """
        for head in self.group_members(group):
            yield from self.walk_span(head)

    # Parts and stints (who performs what)

    def add_stint(
        self, part: Part, stint: Stint, start: SequentialEvent, end: SequentialEvent | None = None
    ) -> None:
        """Records that `part` performs the line from `start` to `end`
        (inclusive), or to the end of the line, however long it grows, if
        `end` is None. Everything branched from those events is covered too.

        `start` must not be a branched head: a branched line is performed by
        whoever performs its parent.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, P5
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> flute, oboe = Part(name="Flute"), Part(name="Oboe")
        >>> graph.add_stint(flute, Stint(), c)
        >>> graph.add_stint(oboe, Stint(transposition=P5), c, d)     # doubling, a fifth up, for two notes
        >>> [len(list(graph.walk_stint(s))) for s in graph.stints(oboe)]
        [2]
        """
        self.add_node(part)
        self.add_node(stint)
        if any(self._graph.in_edges(start, EdgeType.BRANCHES)):
            raise GraphError(
                f"{start!r} is a branched head; it is performed by whoever performs its parent."
            )
        self.add_edge(part, stint, EdgeType.PERFORMS)
        self.add_edge(stint, start, EdgeType.STARTS_AT)
        if end is not None:
            self.add_edge(stint, end, EdgeType.ENDS_AT)

    def stints(self, part: Part) -> Iterator[Stint]:
        """The stints `part` performs, in no particular order.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> flute, stint = Part(name="Flute"), Stint()
        >>> graph.add_stint(flute, stint, c)
        >>> list(graph.stints(flute)) == [stint]
        True
        """
        return self._graph.successors(part, Stint, EdgeType.PERFORMS)

    def add_performs(self, part: Part, group: LineGroup) -> None:
        """Records that `part` plays every line of `group`: one instrument
        with several lines, as a pianist has two hands. A group whose lines
        are different instruments gets a stint per line instead.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, G
        >>> graph = OmkGraph(GraphMeta())
        >>> rh, lh = (NoteEvent(tones={t}) for t in (C, G))
        >>> piano_lines = LineGroup()
        >>> graph.add_group(piano_lines, [rh, lh])
        >>> piano = Part(name="Piano")
        >>> graph.add_performs(piano, piano_lines)
        >>> list(graph.groups(piano)) == [piano_lines], list(graph.stints(piano))
        (True, [])
        """
        self.add_node(part)
        self.add_node(group)
        self.add_edge(part, group, EdgeType.PERFORMS)

    def groups(self, part: Part) -> Iterator[LineGroup]:
        """The groups `part` plays every line of (see `add_performs`)."""
        return self._graph.successors(part, LineGroup, EdgeType.PERFORMS)

    def walk_stint(self, stint: Stint) -> Iterator[SequentialEvent]:
        """The events `stint` covers (`walk_span` from its start to its end).
        The events are yielded as they are; `stint.transposition` is the
        consumer's to apply.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> stint = Stint()
        >>> graph.add_stint(Part(name="Oboe"), stint, c, d)
        >>> [format(next(iter(n.tones))) for n in graph.walk_stint(stint)]
        ['C', 'D']
        """
        start, end = self._stint_bounds(stint)
        return self.walk_span(start, end)

    def _stint_bounds(self, stint: Stint) -> tuple[SequentialEvent, SequentialEvent | None]:
        start = next(self._graph.successors(stint, SequentialEvent, EdgeType.STARTS_AT))
        end = next(self._graph.successors(stint, SequentialEvent, EdgeType.ENDS_AT), None)
        return start, end

    def materialize(self, stint: Stint) -> SequentialEvent:
        """Forks a doubled line: copies everything that defines the music
        `stint` covers into a new line, points the stint at the copy, and
        returns the copy's head. The copy starts exact, so the two parts can
        now diverge; the original events, and any other stint over them, are
        untouched.

        Copied: the events (`walk_span`, so branches come along), and every
        mark, spanner, annotation and lyric attached to them, with all the
        edges among those things. Not copied: relationships to other lines
        (pins to events outside the span), other Parts' stints, and any
        spanner (a slur, a lyric section) that reaches beyond the covered
        events -- such a spanner is left out with an `OmkWarning`, since the
        copy has no event for its other end.

        >>> from openmusickit.objects.marking import Marking, MarkSpanner
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.scoring.symbols import slur, staccato
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, P5
        >>> from openmusickit.systems.wsmn.tonal.tonal_vector import TonalVector
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> graph.add_articulation(Marking(mark=staccato), c)
        >>> graph.add_spanner(MarkSpanner(mark=slur), c, d)
        >>> flute, oboe = Part(name="Flute"), Part(name="Oboe")
        >>> graph.add_stint(flute, Stint(), c)
        >>> oboe_stint = Stint()
        >>> graph.add_stint(oboe, oboe_stint, c, d)
        >>> head = graph.materialize(oboe_stint)
        >>> head == c, head is c, graph.get_previous(head) is None
        (True, False, True)
        >>> sorted(type(n).__name__ for n in graph._graph.predecessors(head))
        ['MarkSpanner', 'Marking', 'Stint']
        >>> graph.transform_tones(head, None, TonalVector.transpose, P5)
        >>> [format(next(iter(n.tones))) for n in graph.walk_stint(oboe_stint)]
        ['G', 'A']
        >>> [format(next(iter(n.tones))) for n in graph.walk_span(c)]
        ['C', 'D', 'E']
        """
        start, end = self._stint_bounds(stint)
        originals = self._covered_content(list(self.walk_span(start, end)))

        # one memo across the whole copy, so what the originals share (the Word
        # behind a run of syllables) the copies share too
        memo: dict[int, object] = {}
        copies = {original.id: _fork(original, memo) for original in originals}
        for copied in copies.values():
            self.add_node(copied)
        for original in originals:
            for edge in self._graph.out_edges(original):
                target = self._graph.get_target_of_edge(edge)
                if target.id in copies:
                    self._graph.add_edge(copies[original.id], copies[target.id], _fork(edge, memo))

        for edge_type in (EdgeType.STARTS_AT, EdgeType.ENDS_AT):
            for edge in list(self._graph.out_edges(stint, edge_type)):
                self.remove_edge(edge)
        self.add_edge(stint, copies[start.id], EdgeType.STARTS_AT)
        if end is not None:
            self.add_edge(stint, copies[end.id], EdgeType.ENDS_AT)
        return copies[start.id]

    def _covered_content(self, events: list[SequentialEvent]) -> list[OmkObject]:
        """`events` plus everything attached to them that defines the music
        there: marks, annotations, spanners, lyric syllables, and in turn
        whatever is attached to those (a lyric section over the syllables).
        Stints and stack groups are not content, and a spanner with an end outside the set is
        dropped with a warning."""
        content: dict[UUID, OmkObject] = {event.id: event for event in events}
        queue = deque(events)
        while queue:
            node = queue.popleft()
            for attacher in self._attachers(node):
                if attacher.id not in content and not isinstance(attacher, Stint | StackGroup):
                    content[attacher.id] = attacher
                    queue.append(attacher)
        for node in list(content.values()):
            if isinstance(node, Spanner) and not all(
                endpoint.id in content
                for edge_type in (EdgeType.STARTS_AT, EdgeType.ENDS_AT)
                for endpoint in self._graph.successors(node, edge_type=edge_type)
            ):
                warnings.warn(
                    f"{node!r} was not copied: it reaches beyond the events the stint covers.",
                    OmkWarning,
                    stacklevel=3,
                )
                del content[node.id]
        return list(content.values())

    def _attachers(self, node: OmkObject) -> Iterator[OmkObject]:
        """The things attached to `node`: what marks, annotates or spans it,
        and the syllables it sings."""
        for edge_type in (EdgeType.MARKS, EdgeType.ANNOTATES, EdgeType.STARTS_AT, EdgeType.ENDS_AT):
            yield from self._graph.predecessors(node, edge_type=edge_type)
        yield from self._graph.successors(node, edge_type=EdgeType.LYRIC)

    # Scores: the work's metadata, naming its top-level lines and parts

    def add_line_to_score(self, score: Score, head: SequentialEvent) -> None:
        """Records that the line starting at `head` is one of `score`'s.

        `head` must be the head of a line (no NEXT in) and not branched: a
        branched line is in the score through its parent's head, the same
        rule as `add_to_group`. The edge is a plain CONTAINS: a Score is not
        a timing origin, so nothing is said about when the line starts (pins
        and groups say that). Once per score.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.score import Score
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, f = (NoteEvent(tones={t}) for t in (C, D, E, F))
        >>> graph.add_line([c, d])
        >>> graph.add_line([e, f])
        >>> score = Score(title="Two lines")
        >>> graph.add_line_to_score(score, c)
        >>> graph.add_line_to_score(score, e)
        >>> sorted(format(next(iter(n.tones))) for n in graph.score_lines(score))
        ['C', 'E']
        >>> list(graph.scores_of(c)) == [score]
        True
        >>> graph.relative_onset(score, c)  # a Score is not a timing node
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: No timing path connects Score(...) to NoteEvent(...).
        >>> graph.add_line_to_score(score, d)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: NoteEvent(...) is not the head of a line.

        Raises
        ------
        GraphError
            if `head` is not the head of a line, is branched, or is already in `score`.
        """
        self.add_node(score)
        self.add_node(head)
        if self.get_previous(head) is not None:
            raise GraphError(f"{head!r} is not the head of a line.")
        if any(self._graph.in_edges(head, EdgeType.BRANCHES)):
            raise GraphError(
                f"{head!r} is branched from another line; it is in the score through its parent."
            )
        self.add_edge(score, head, EdgeType.CONTAINS)

    def add_part_to_score(self, score: Score, part: Part) -> None:
        """Records that `part` is one of `score`'s parts. A part with no
        music yet (an orchestration sketch) is allowed.

        >>> from openmusickit.objects.score import Score
        >>> graph = OmkGraph(GraphMeta())
        >>> score, flute = Score(title="Sketch"), Part(name="Flute")
        >>> graph.add_part_to_score(score, flute)
        >>> list(graph.score_parts(score)) == [flute], list(graph.scores_of(flute)) == [score]
        (True, True)
        >>> list(graph.stints(flute))
        []

        Raises
        ------
        GraphError
            if `part` is already in `score`.
        """
        self.add_node(score)
        self.add_node(part)
        self.add_edge(score, part, EdgeType.CONTAINS)

    def score_lines(self, score: Score) -> Iterator[SequentialEvent]:
        """The heads of the top-level lines of `score`, in no particular order."""
        return self._graph.successors(score, SequentialEvent, EdgeType.CONTAINS)

    def score_parts(self, score: Score) -> Iterator[Part]:
        """The parts of `score`, in no particular order."""
        return self._graph.successors(score, Part, EdgeType.CONTAINS)

    def add_sync_line_to_score(self, score: Score, sync_line: SyncLine) -> None:
        """Records that `sync_line` is one of `score`'s: a timeline the work
        is measured against, such as a bar grid that every part's bar lines
        are pinned to, or the film a cue score is written to. The edge is a
        plain CONTAINS, as for the score's lines and parts.

        >>> from openmusickit.objects.score import Score
        >>> from openmusickit.systems.wsmn.temporal.wsmn import WSMN_TEMPORAL
        >>> graph = OmkGraph(GraphMeta())
        >>> score, bars = Score(title="Quartet"), SyncLine(temporal_system=WSMN_TEMPORAL, name="bars")
        >>> graph.add_sync_line_to_score(score, bars)
        >>> list(graph.score_sync_lines(score)) == [bars], list(graph.scores_of(bars)) == [score]
        (True, True)

        Raises
        ------
        GraphError
            if `sync_line` is already in `score`.
        """
        self.add_node(score)
        self.add_node(sync_line)
        self.add_edge(score, sync_line, EdgeType.CONTAINS)

    def score_sync_lines(self, score: Score) -> Iterator[SyncLine]:
        """The sync lines of `score`, in no particular order."""
        return self._graph.successors(score, SyncLine, EdgeType.CONTAINS)

    def scores_of(self, node: OmkObject) -> Iterator[Score]:
        """The scores that hold `node`, a line head, a Part or a SyncLine."""
        return self._graph.predecessors(node, Score, EdgeType.CONTAINS)

    def walk_score(self, score: Score) -> Iterator[SequentialEvent]:
        """Every event of every line of `score`, line by line (the lines in
        no particular order): `walk_span` from each head, so second voices
        come along and pins are not entered,
        and for every Section met (a roadmap's), the lines it holds,
        as `walk_section` walks them.
        Each event is yielded once.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.score import Score
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, A
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, a = (NoteEvent(tones={t}) for t in (C, D, E, A))
        >>> graph.add_line([c, d])
        >>> graph.add_line([e])
        >>> graph.add_line([a])
        >>> graph.add_branch(d, a)   # a second voice under d
        >>> score = Score()
        >>> graph.add_line_to_score(score, c)
        >>> graph.add_line_to_score(score, e)
        >>> sorted(format(next(iter(n.tones))) for n in graph.walk_score(score))
        ['A', 'C', 'D', 'E']

        A score that holds a roadmap plays what its sections hold:

        >>> from openmusickit.objects.section import Section
        >>> verse, chorus = Section(kind="verse"), Section(kind="chorus")
        >>> song = Score(title="Song")
        >>> graph.add_line([verse, chorus])
        >>> graph.add_line_to_score(song, verse)
        >>> graph.add_to_section(verse, c)
        >>> graph.add_to_section(chorus, e)
        >>> played = [n for n in graph.walk_score(song) if isinstance(n, NoteEvent)]
        >>> sorted(format(next(iter(n.tones))) for n in played)
        ['A', 'C', 'D', 'E']
        """
        seen: set[UUID] = set()
        for head in self.score_lines(score):
            yield from self._walk_held(head, seen)

    # Sections: parts of a piece, and the roadmap through them

    def add_to_section(self, section: Section, head: SequentialEvent) -> None:
        """Records that the line starting at `head` sounds in `section`.

        `head` must be the head of a line (no NEXT in) and not branched,
        the same rule as `add_to_group` and `add_line_to_score`.
        The edge is a plain CONTAINS:
        a Section is not a timing origin,
        so nothing is said about when the line starts (pins and groups say that).
        A line may be in any number of sections.
        When `head` is a Section, `section` plays it,
        and the whole roadmap that starts there.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.section import Section
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, G
        >>> graph = OmkGraph(GraphMeta())
        >>> tune, groove = [NoteEvent(tones={C}), NoteEvent(tones={D})], [NoteEvent(tones={G})]
        >>> graph.add_line(tune)
        >>> graph.add_line(groove)
        >>> refrain = Section(kind="refrain")
        >>> graph.add_to_section(refrain, tune[0])
        >>> graph.add_to_section(refrain, groove[0])
        >>> sorted(format(next(iter(n.tones))) for n in graph.section_members(refrain))
        ['C', 'G']
        >>> graph.relative_onset(tune[0], groove[0])  # nothing says how they line up
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: No timing path connects NoteEvent(...) to NoteEvent(...).
        >>> graph.add_to_section(refrain, tune[1])
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: NoteEvent(...) is not the head of a line.
        >>> graph.add_to_section(refrain, refrain)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Section(...) would hold itself through Section(...).

        Raises
        ------
        GraphError
            if `head` is not the head of a line, is branched, is already in `section`,
            or is `section` or holds it, directly or through the sections it holds.
        """
        self.add_node(section)
        self.add_node(head)
        if self.get_previous(head) is not None:
            raise GraphError(f"{head!r} is not the head of a line.")
        if any(self._graph.in_edges(head, EdgeType.BRANCHES)):
            raise GraphError(
                f"{head!r} is branched from another line; it is in the section through its parent."
            )
        if any(event is section for event in self._walk_held(head, set())):
            raise GraphError(f"{section!r} would hold itself through {head!r}.")
        self.add_edge(section, head, EdgeType.CONTAINS)

    def section_members(self, section: Section) -> Iterator[SequentialEvent]:
        """The heads of the lines in `section`, in no particular order."""
        return self._graph.successors(section, SequentialEvent, EdgeType.CONTAINS)

    def sections_of(self, head: SequentialEvent) -> Iterator[Section]:
        """The sections that hold the line starting at `head`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.section import Section
        >>> from openmusickit.systems.wsmn.tonal.symbols import G
        >>> graph = OmkGraph(GraphMeta())
        >>> groove = NoteEvent(tones={G})
        >>> verse, chorus = Section(kind="verse"), Section(kind="chorus")
        >>> graph.add_to_section(verse, groove)
        >>> graph.add_to_section(chorus, groove)    # one groove under both
        >>> sorted(section.name for section in graph.sections_of(groove))
        ['chorus', 'verse']
        """
        return self._graph.predecessors(head, Section, EdgeType.CONTAINS)

    def walk_section(self, section: Section) -> Iterator[SequentialEvent]:
        """Every event that sounds in `section`, line by line (the lines in
        no particular order): `walk_span` from each head it holds,
        and for every Section met on the way, the lines that one holds.
        Each event is yielded once,
        however many of the sections met hold its line.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.objects.section import Section
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, G
        >>> graph = OmkGraph(GraphMeta())
        >>> tune, bass = [NoteEvent(tones={C}), NoteEvent(tones={D})], [NoteEvent(tones={G})]
        >>> graph.add_line(tune)
        >>> graph.add_line(bass)
        >>> verse, second = Section(kind="verse"), Section(kind="verse", number=2)
        >>> graph.add_to_section(verse, tune[0])
        >>> graph.add_to_section(second, verse)      # verse 2 plays the verse...
        >>> graph.add_to_section(second, bass[0])    # ...with a bass line of its own
        >>> notes = [n for n in graph.walk_section(second) if isinstance(n, NoteEvent)]
        >>> sorted(format(next(iter(n.tones))) for n in notes)
        ['C', 'D', 'G']
        """
        seen = {section.id}
        for head in self.section_members(section):
            yield from self._walk_held(head, seen)

    def _walk_held(self, head: SequentialEvent, seen: set[UUID]) -> Iterator[SequentialEvent]:
        """`walk_span` from `head`, and after each Section met, everything it holds,
        with the events already yielded shared down the recursion, so a line held
        by several sections, or a containment cycle read from a file, is entered once."""
        for event in self._walk_span(head, None, seen):
            yield event
            if isinstance(event, Section):
                for member in self.section_members(event):
                    yield from self._walk_held(member, seen)

    # Stacks: the order in which things are drawn one above another

    def add_stacked(self, upper: Stackable, lower: Stackable) -> None:
        """Places `lower` directly below `upper`: one STACKS_ABOVE edge.

        A stack is a chain, as a line is: a node has at most one thing
        directly above it and one directly below. What stacks is a Part, a
        `LineGroup`, the head of a line (not branched: a branched line is
        stacked through its parent) or a `SyncLine`. A stack says only the
        order in which things are drawn; it says nothing about time, who
        plays what, or which lines share a staff. Several unconnected stacks
        are allowed: an order that is only partly known.

        >>> graph = OmkGraph(GraphMeta())
        >>> violin, viola, cello = (Part(name=n) for n in ("Violin", "Viola", "Cello"))
        >>> graph.add_stacked(violin, viola)
        >>> graph.stacked_below(violin) is viola, graph.stacked_above(violin)
        (True, None)
        >>> graph.add_stacked(cello, viola)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Part(name='Viola') already has something stacked above it.
        >>> graph.add_stacked(viola, violin)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Stacking Part(name='Violin') below Part(name='Viola') would close a cycle.

        Raises
        ------
        GraphError
            if `upper` already has something below it, `lower` already has
            something above it, the edge would close a cycle, or either node
            is not something that stacks.
        """
        self.add_node(upper)
        self.add_node(lower)
        self._check_stackable(upper)
        self._check_stackable(lower)
        if self.stacked_below(upper) is not None:
            raise GraphError(f"{upper!r} already has something stacked below it.")
        if self.stacked_above(lower) is not None:
            raise GraphError(f"{lower!r} already has something stacked above it.")
        if any(node is upper for node in self.walk_stack(lower)):
            raise GraphError(f"Stacking {lower!r} below {upper!r} would close a cycle.")
        self.add_edge(upper, lower, EdgeType.STACKS_ABOVE)

    def _check_stackable(self, node: OmkObject) -> None:
        if not isinstance(node, Stackable):
            raise GraphError(
                f"{node!r} does not stack: only a Part, a LineGroup, a line head or a SyncLine does."
            )
        if isinstance(node, SequentialEvent):
            if self.get_previous(node) is not None:
                raise GraphError(f"{node!r} is not the head of a line.")
            if any(self._graph.in_edges(node, EdgeType.BRANCHES)):
                raise GraphError(
                    f"{node!r} is branched from another line; it is stacked through its parent."
                )

    def add_stack(self, members: Iterable[Stackable]) -> None:
        """Stacks `members` from the top down, each directly below the one
        before (see `add_stacked`).

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, G
        >>> graph = OmkGraph(GraphMeta())
        >>> rh, lh = NoteEvent(tones={C}), NoteEvent(tones={G})
        >>> graph.add_stack([rh, lh])   # the right hand's line above the left's
        >>> list(graph.walk_stack(rh)) == [rh, lh]
        True
        """
        members = list(members)
        for member in members:
            self.add_node(member)
        for upper, lower in zip(members, members[1:], strict=False):
            self.add_stacked(upper, lower)

    def insert_stacked(self, node: Stackable, upper: Stackable, lower: Stackable) -> None:
        """Puts `node` between `upper` and `lower`, which are directly stacked.

        >>> graph = OmkGraph(GraphMeta())
        >>> flute, oboe, clarinet = (Part(name=n) for n in ("Flute", "Oboe", "Clarinet"))
        >>> graph.add_stack([flute, clarinet])
        >>> graph.insert_stacked(oboe, flute, clarinet)
        >>> [part.name for part in graph.walk_stack(flute)]
        ['Flute', 'Oboe', 'Clarinet']

        Raises
        ------
        GraphError
            if `lower` is not directly below `upper`, `node` is already in a
            stack, or `node` is not something that stacks.
        """
        edge = self.get_edge(upper, lower, EdgeType.STACKS_ABOVE)
        self.add_node(node)
        self._check_stackable(node)
        if self.stacked_above(node) is not None or self.stacked_below(node) is not None:
            raise GraphError(f"{node!r} is already in a stack; take it out first.")
        self.remove_edge(edge)
        self.add_stacked(upper, node)
        self.add_stacked(node, lower)

    def stacked_below(self, node: Stackable) -> Stackable | None:
        """What is directly below `node` in its stack, or None at the bottom."""
        return next(self._graph.successors(node, edge_type=EdgeType.STACKS_ABOVE), None)

    def stacked_above(self, node: Stackable) -> Stackable | None:
        """What is directly above `node` in its stack, or None at the top."""
        return next(self._graph.predecessors(node, edge_type=EdgeType.STACKS_ABOVE), None)

    def walk_stack(self, node: Stackable) -> Iterator[Stackable]:
        """`node` and everything stacked below it, top to bottom."""
        current: Stackable | None = node
        while current is not None:
            yield current
            current = self.stacked_below(current)

    def _walk_stack_up(self, node: Stackable) -> Iterator[Stackable]:
        current: Stackable | None = node
        while current is not None:
            yield current
            current = self.stacked_above(current)

    def remove_from_stack(self, node: Stackable) -> None:
        """Takes `node` out of its stack, joining what was above it to what
        was below. A `StackGroup` that started or ended at `node` now starts
        or ends at its neighbour inside the group; a group of `node` alone is
        removed. `node` stays on the graph.

        >>> from openmusickit.systems.wsmn.scoring.symbols import bracket
        >>> graph = OmkGraph(GraphMeta())
        >>> flute, oboe, violin, viola = (Part(name=n) for n in ("Flute", "Oboe", "Violin", "Viola"))
        >>> graph.add_stack([flute, oboe, violin, viola])
        >>> strings = StackGroup(name="Strings", shape=bracket)
        >>> graph.add_stack_group(strings, violin, viola)
        >>> graph.remove_from_stack(violin)
        >>> [part.name for part in graph.walk_stack(flute)]
        ['Flute', 'Oboe', 'Viola']
        >>> [part.name for part in graph.stack_group_members(strings)]
        ['Viola']
        """
        upper, lower = self.stacked_above(node), self.stacked_below(node)
        for group in list(self._graph.predecessors(node, StackGroup, EdgeType.STARTS_AT)):
            first, last = self._stack_group_bounds(group)
            if last is node:
                self.remove_node(group)
                continue
            self.remove_edge(self.get_edge(group, node, EdgeType.STARTS_AT))
            self.add_edge(group, lower, EdgeType.STARTS_AT)
        for group in list(self._graph.predecessors(node, StackGroup, EdgeType.ENDS_AT)):
            self.remove_edge(self.get_edge(group, node, EdgeType.ENDS_AT))
            self.add_edge(group, upper, EdgeType.ENDS_AT)
        if upper is not None:
            self.remove_edge(self.get_edge(upper, node, EdgeType.STACKS_ABOVE))
        if lower is not None:
            self.remove_edge(self.get_edge(node, lower, EdgeType.STACKS_ABOVE))
        if upper is not None and lower is not None:
            self.add_edge(upper, lower, EdgeType.STACKS_ABOVE)

    def add_stack_group(self, group: StackGroup, first: Stackable, last: Stackable) -> None:
        """Places `group` over a run of a stack, from `first` down to `last`
        (inclusive), with STARTS_AT and ENDS_AT edges.

        >>> from openmusickit.systems.wsmn.scoring.symbols import brace, bracket
        >>> graph = OmkGraph(GraphMeta())
        >>> oboe, violin_1, violin_2, viola = (
        ...     Part(name=n) for n in ("Oboe", "Violin 1", "Violin 2", "Viola"))
        >>> graph.add_stack([oboe, violin_1, violin_2, viola])
        >>> strings, violins = StackGroup(name="Strings", shape=bracket), StackGroup(shape=brace)
        >>> graph.add_stack_group(strings, violin_1, viola)
        >>> graph.add_stack_group(violins, violin_1, violin_2)   # nested
        >>> [part.name for part in graph.stack_group_members(violins)]
        ['Violin 1', 'Violin 2']
        >>> graph.add_stack_group(StackGroup(), viola, violin_1)
        Traceback (most recent call last):
        ...
        openmusickit.errors.GraphError: Part(name='Violin 1') is not at or below Part(name='Viola') in a stack.

        Raises
        ------
        GraphError
            if `last` is neither `first` nor stacked somewhere below it, or
            `first` is not something that stacks.
        """
        self.add_node(first)
        self.add_node(last)
        self._check_stackable(first)
        if not any(member is last for member in self.walk_stack(first)):
            raise GraphError(f"{last!r} is not at or below {first!r} in a stack.")
        self.add_node(group)
        self.add_edge(group, first, EdgeType.STARTS_AT)
        self.add_edge(group, last, EdgeType.ENDS_AT)

    def _stack_group_bounds(self, group: StackGroup) -> tuple[Stackable, Stackable]:
        first = next(self._graph.successors(group, edge_type=EdgeType.STARTS_AT))
        last = next(self._graph.successors(group, edge_type=EdgeType.ENDS_AT))
        return first, last

    def stack_group_members(self, group: StackGroup) -> Iterator[Stackable]:
        """The members of `group`, from first to last."""
        first, last = self._stack_group_bounds(group)
        for member in self.walk_stack(first):
            yield member
            if member is last:
                return

    def stack_groups_of(self, node: Stackable) -> Iterator[StackGroup]:
        """The groups whose run includes `node`, in no particular order.

        >>> from openmusickit.systems.wsmn.scoring.symbols import bracket
        >>> graph = OmkGraph(GraphMeta())
        >>> oboe, violin, viola = (Part(name=n) for n in ("Oboe", "Violin", "Viola"))
        >>> graph.add_stack([oboe, violin, viola])
        >>> strings = StackGroup(name="Strings", shape=bracket)
        >>> graph.add_stack_group(strings, violin, viola)
        >>> list(graph.stack_groups_of(viola)) == [strings], list(graph.stack_groups_of(oboe))
        (True, [])
        """
        at_or_below = {member.id for member in self.walk_stack(node)}
        for member in self._walk_stack_up(node):
            for group in self._graph.predecessors(member, StackGroup, EdgeType.STARTS_AT):
                if self._stack_group_bounds(group)[1].id in at_or_below:
                    yield group

    # Sync lines: a named origin that music pins to

    def add_sync_line(self, sync_line: SyncLine) -> None:
        """Puts `sync_line` on the graph, with no points yet.

        `create_sync_point` and `sync_event` add it for you, so this is only
        needed for a timeline that has no points so far.

        Removing a sync line is not the inverse of building one: unlike a
        group, whose member heads exist before they join it, a sync line's
        points are created by `create_sync_point`, so `remove_node(sync_line)`
        leaves them behind. Undo a sync line by removing each pin, then each
        point, then the line.

        >>> from openmusickit.values.time.clock_time import CLOCK_TIME
        >>> graph = OmkGraph(GraphMeta())
        >>> film = SyncLine(temporal_system=CLOCK_TIME, name="Reel 1")
        >>> graph.add_sync_line(film)
        >>> graph.sync_points(film)
        []
        """
        self.add_node(sync_line)

    def add_sync_point(self, sync_line: SyncLine, point: SyncPoint) -> None:
        """Puts `point` on `sync_line` at the point's own offset.

        Use this for a point you have built yourself, to give it a name or a
        description; `create_sync_point` is the usual way in.

        The offset must be measurable, because the line's points are ordered by
        it, and must belong to the line's temporal system (or be a
        `ZeroDuration`, which belongs to every system). A point is on at most
        one sync line, and no two points on one line share an offset.

        >>> from openmusickit.values.time.clock_time import CLOCK_TIME, ClockDuration
        >>> graph = OmkGraph(GraphMeta())
        >>> film = SyncLine(temporal_system=CLOCK_TIME)
        >>> slam = SyncPoint(offset=ClockDuration.from_seconds(5), name="door slams")
        >>> graph.add_sync_point(film, slam)
        >>> graph.sync_points(film) == [slam], graph.sync_line_of(slam) is film
        (True, True)

        Raises
        ------
        TypeError
            if `point.offset` is not a `Measurable`.
        TemporalCompatibilityError
            if `point.offset` is not in `sync_line`'s temporal system.
        GraphError
            if `point` is already on another sync line, if another point of
            `sync_line` has an equal offset, or if `point` is already on
            `sync_line`.
        """
        offset = point.offset
        if not isinstance(offset, Measurable):
            raise TypeError(
                f"A SyncPoint's offset must be a Measurable, not {type(offset).__name__}: "
                "a sync line orders its points by their offsets."
            )
        if not sync_line.temporal_system.compatible_with(offset.temporal_system):
            raise TemporalCompatibilityError(
                f"Cannot place an offset in {offset.temporal_system.name} on a sync line "
                f"in {sync_line.temporal_system.name}. "
                "Convert the offset first with a TemporalRatio."
            )
        self.add_node(sync_line)
        self.add_node(point)
        held_by = self.sync_line_of(point)
        if held_by is not None and held_by is not sync_line:
            raise GraphError(f"{point!r} is already on another sync line.")
        for other in self.sync_points(sync_line):
            if other is not point and other.offset == offset:
                raise GraphError(f"{sync_line!r} already has a point at {offset!r}.")
        self.add_edge(sync_line, point, EdgeType.CONTAINS)

    def create_sync_point(self, sync_line: SyncLine, offset: Duration) -> SyncPoint:
        """The point of `sync_line` at `offset`, made if it is not there yet.

        This may return a point it did not create: offsets are compared by
        length, as durations always are, so `MetricalDuration(1, 2)` finds a
        point built as `MetricalDuration(2, 4)`. A caller that needs to know
        whether anything was added should consult `sync_points` first.

        >>> from openmusickit.values.time.clock_time import CLOCK_TIME, ClockDuration
        >>> graph = OmkGraph(GraphMeta())
        >>> film = SyncLine(temporal_system=CLOCK_TIME)
        >>> first = graph.create_sync_point(film, ClockDuration.from_seconds(5))
        >>> graph.create_sync_point(film, ClockDuration.from_milliseconds(5000)) is first
        True
        >>> len(graph.sync_points(film))
        1

        Raises
        ------
        TypeError, TemporalCompatibilityError
            as `add_sync_point` does, for an offset that cannot be placed.
        """
        self.add_node(sync_line)
        if isinstance(offset, Measurable):
            for point in self.sync_points(sync_line):
                if point.offset == offset:
                    return point
        point = SyncPoint(offset=offset)
        self.add_sync_point(sync_line, point)
        return point

    def sync_event(
        self,
        event: SequentialEvent,
        sync_line: SyncLine,
        offset: Duration,
        anchor: TimingAnchor = TimingAnchor.ONSET,
    ) -> SyncPoint:
        """Says that `event` happens at `offset` on `sync_line`, and returns
        that point.

        The point is found or made (`create_sync_point`) and the event is
        pinned to it with an ordinary SIMULTANEOUS edge. There is no
        displacement: the point *is* where the event falls. With
        `anchor=OFFSET` it is the event's *release* that lands on the point,
        which is how "this note ends on the cue" is said; as with any
        offset-anchored edge, that contributes nothing while the event's
        duration is unknown.

        Several events may share one point, and that is how they are asserted
        simultaneous with each other.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.values.time.clock_time import CLOCK_TIME, ClockDuration
        >>> from openmusickit.systems.wsmn.temporal.symbols import whole
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> line = [NoteEvent(tones={t}, duration=whole) for t in (C, D, E)]
        >>> graph.add_line(line)
        >>> film = SyncLine(temporal_system=CLOCK_TIME, name="Reel 1")
        >>> start = graph.sync_event(line[0], film, ClockDuration.from_seconds(5))
        >>> cue = graph.sync_event(line[2], film, ClockDuration.from_seconds(9))
        >>> graph.relative_onset(start, cue)          # along the timeline
        ClockDuration(microseconds=4000000)
        >>> graph.relative_onset(line[0], line[2])    # and through the music, in its own units
        MetricalDuration(2, 1)
        >>> graph.relative_onset(line[0], start)
        ZeroDuration()
        """
        point = self.create_sync_point(sync_line, offset)
        self.add_simultaneous(event, point, anchor=anchor)
        return point

    def sync_points(self, sync_line: SyncLine) -> list[SyncPoint]:
        """The points of `sync_line`, earliest offset first.

        Unlike the graph's other readers this one is ordered and eager: a
        timeline's points have a meaningful order, and sorting them means
        holding them all.
        """
        points = self._graph.successors(sync_line, SyncPoint, EdgeType.CONTAINS)
        return sorted(points, key=lambda point: point.offset)

    def sync_line_of(self, point: SyncPoint) -> SyncLine | None:
        """The sync line `point` is on, or None if it is on none."""
        return next(self._graph.predecessors(point, SyncLine, EdgeType.CONTAINS), None)

    def remove_sync_line(self, sync_line: SyncLine) -> None:
        """Takes `sync_line` off the graph with its points and every pin to
        them, and out of any Score that holds it: the undo of building one
        (`add_sync_line` explains why `remove_node` alone is not).
        The music the points were pinned to is untouched.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.values.time.clock_time import CLOCK_TIME, ClockDuration
        >>> from openmusickit.systems.wsmn.tonal.symbols import C
        >>> graph = OmkGraph(GraphMeta())
        >>> note = NoteEvent(tones={C})
        >>> graph.add_line([note])
        >>> film = SyncLine(temporal_system=CLOCK_TIME)
        >>> _ = graph.sync_event(note, film, ClockDuration.from_seconds(5))
        >>> graph.remove_sync_line(film)
        >>> [type(n).__name__ for n in graph.nodes()], list(graph.edges())
        (['NoteEvent'], [])
        """
        for point in self.sync_points(sync_line):
            self.remove_node(point)
        self.remove_node(sync_line)

    def synced_events(self, point: SyncPoint) -> Iterator[SequentialEvent]:
        """The events pinned to `point`, in no particular order.

        Both directions of pin are read, so an event pinned by hand the other
        way round is still found.
        """
        yield from self._graph.predecessors(point, SequentialEvent, EdgeType.SIMULTANEOUS)
        yield from self._graph.successors(point, SequentialEvent, EdgeType.SIMULTANEOUS)

    def check_sync_alignment(
        self, sync_line: SyncLine | None = None
    ) -> list[tuple[SyncPoint, SyncPoint]]:
        """Checks that the points of a sync line run in the same order as the
        music pinned to them.

        For each neighbouring pair of points, the events pinned to them are
        compared: whichever way round the offsets say they fall, the music must
        agree, and events the music makes simultaneous must not be pinned to
        two different points. Each disagreeing pair is returned, with an
        `OmkWarning`; like `check_alignment` this reports rather than raises,
        because a source that says two contradictory things is a fact about the
        source.

        Only the *order* is checked, never the distance. Comparing the interval
        between two offsets against the elapsed music would need both to be
        paced the same way, and a temporal system does not say that: two
        stretches of metrical music at different tempos cover the same real
        time in different numbers of quarter notes, so a metrical sync line's
        offsets could only ever agree with one of them. Order survives any
        tempo, which is why it is what can be checked -- across temporal
        systems as much as within one.

        Nothing is reported where nothing can be: a distance that does not
        reduce to a number has no direction to compare, and two events on
        different points that are not otherwise related have no relative onset at all
        (the walk does not cross a sync line), so a freshly pinned timeline is
        silent. What this catches is a timeline that contradicts music related
        some other way -- one long line, a group, a chain of pins, a shared
        point.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.values.time.clock_time import CLOCK_TIME, ClockDuration
        >>> from openmusickit.systems.wsmn.temporal.symbols import whole
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> line = [NoteEvent(tones={t}, duration=whole) for t in (C, D, E)]
        >>> graph.add_line(line)
        >>> film = SyncLine(temporal_system=CLOCK_TIME)
        >>> _ = graph.sync_event(line[0], film, ClockDuration.from_seconds(9))
        >>> _ = graph.sync_event(line[2], film, ClockDuration.from_seconds(5))
        >>> import warnings
        >>> with warnings.catch_warnings(record=True) as caught:
        ...     warnings.simplefilter("always")
        ...     conflicts = graph.check_sync_alignment(film)
        >>> len(conflicts), "runs the other way" in str(caught[0].message)
        (1, True)
        """
        lines = [sync_line] if sync_line is not None else self._graph.nodes(SyncLine)
        conflicts: list[tuple[SyncPoint, SyncPoint]] = []
        for line in lines:
            points = self.sync_points(line)
            for earlier, later in zip(points, points[1:], strict=False):
                if self._sync_pair_disagrees(earlier, later):
                    conflicts.append((earlier, later))
        return conflicts

    def _sync_pair_disagrees(self, earlier: SyncPoint, later: SyncPoint) -> bool:
        """Whether the music pinned to two points of one line contradicts the
        order of their offsets, warning once for the first contradiction."""
        # the offsets are Measurable (`add_sync_point` refuses any other), so
        # their difference always has a sign; the music's need not
        gap = later.offset - earlier.offset
        expected = _sign(gap)
        for before in self.synced_events(earlier):
            for after in self.synced_events(later):
                found = self._relative_onset(before, after, ignoring=None)
                if found is None:
                    continue
                direction = _sign(found)
                if direction is None or direction == expected:
                    continue
                warnings.warn(
                    f"{later!r} is {gap!r} after {earlier!r} on their sync line, "
                    f"but the music between the events pinned to them "
                    f"runs the other way ({found!r}).",
                    OmkWarning,
                    stacklevel=3,
                )
                return True
        return False

    # Annotations (articulations, memos, analysis)

    def add_articulation(self, articulation: Marking, obj: OmkObject) -> None:
        """Places a mark on one event, with a MARKS edge from the mark to the event.

        >>> from openmusickit.objects.marking import Marking
        >>> from openmusickit.systems.wsmn.scoring.symbols import staccato
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> dot = Marking(mark=staccato)
        >>> graph.add_articulation(dot, c)
        >>> graph.get_edge(dot, c, EdgeType.MARKS).type
        <EdgeType.MARKS: 'marks'>
        """
        self.add_node(articulation)
        self.add_edge(articulation, obj, EdgeType.MARKS)

    def add_annotation(self, annotation: OmkObject, obj: OmkObject) -> None:
        """Attaches any object to another as an annotation (a memo, an
        analysis figure), with an ANNOTATES edge from the annotation to the object.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d])
        >>> memo = OmkObject()
        >>> graph.add_annotation(memo, c)
        >>> graph.get_edge(memo, c, EdgeType.ANNOTATES).type
        <EdgeType.ANNOTATES: 'annotates'>
        """
        self.add_node(annotation)
        self.add_edge(annotation, obj, EdgeType.ANNOTATES)

    # Spanners (slurs, crescendos, phrasing)

    def add_spanner(
        self, spanner: Spanner, start: SequentialEvent, end: SequentialEvent | None = None
    ) -> None:
        """Places a spanner over the events from `start` to `end`, with
        STARTS_AT and ENDS_AT edges from the spanner to them.

        With `end=None` the spanner is open: it runs from `start` to the end
        of the line, however long it grows, as a `Stint` with no end does.
        That is how a pedal held to the last bar, a `rit.` with no `a tempo`,
        or an `una corda` that is never lifted is recorded.

        >>> from openmusickit.objects.marking import MarkSpanner
        >>> from openmusickit.systems.wsmn.scoring.symbols import slur, una_corda
        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> arc = MarkSpanner(mark=slur)
        >>> graph.add_spanner(arc, c, d)
        >>> graph.get_edge(arc, c, EdgeType.STARTS_AT).type, graph.get_edge(arc, d, EdgeType.ENDS_AT).type
        (<EdgeType.STARTS_AT: 'starts_at'>, <EdgeType.ENDS_AT: 'ends_at'>)
        >>> soft = MarkSpanner(mark=una_corda)
        >>> graph.add_spanner(soft, d)
        >>> graph.spanner_end(soft) is None, graph.spanner_end(arc) is d
        (True, True)
        """
        self.add_node(spanner)
        self.add_edge(spanner, start, EdgeType.STARTS_AT)
        if end is not None:
            self.add_edge(spanner, end, EdgeType.ENDS_AT)

    def spanner_start(self, spanner: Spanner) -> SequentialEvent:
        """The event `spanner` starts at.

        Raises
        ------
        GraphError
            if `spanner` has no STARTS_AT edge.
        """
        start = next(self._graph.successors(spanner, SequentialEvent, EdgeType.STARTS_AT), None)
        if start is None:
            raise GraphError(f"{spanner!r} starts nowhere: it has no STARTS_AT edge.")
        return start

    def spanner_end(self, spanner: Spanner) -> SequentialEvent | None:
        """The event `spanner` ends at, or None for an open spanner
        (one that runs to the end of its line)."""
        return next(self._graph.successors(spanner, SequentialEvent, EdgeType.ENDS_AT), None)

    # Lyrics

    def add_lyrics(
        self,
        lyrics: str | Iterable[LyricSyllable],
        section: LyricSection | None = None,
        after: LyricSyllable | None = None,
    ) -> list[LyricSyllable]:
        """Adds a line of lyric syllables, joined by NEXT edges.

        A string is parsed with `parse_lyrics`. `section`, if given, is added
        as a Spanner over the first and last syllable. `after` appends the
        line to an existing one. Returns the syllables in order, ready for
        `zip_lyrics_to_objects`.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F
        >>> graph = OmkGraph(GraphMeta())
        >>> notes = [NoteEvent(tones={tone}) for tone in (C, D, E, F)]
        >>> graph.add_line(notes)
        >>> verse = LyricSection(section_type="verse", section_number=1, language="la")
        >>> syllables = graph.add_lyrics("Al-le-lu-ia", section=verse)
        >>> graph.zip_lyrics_to_objects(syllables[0], notes[0])
        >>> " ".join(str(s) for s in syllables)
        'Al - - le - - lu - - ia'
        >>> graph.get_next(syllables[0]) is syllables[1], graph.get_next(syllables[-1])
        (True, None)
        >>> graph.get_edge(verse, syllables[0], EdgeType.STARTS_AT).type
        <EdgeType.STARTS_AT: 'starts_at'>
        >>> graph.get_edge(verse, syllables[-1], EdgeType.ENDS_AT).type
        <EdgeType.ENDS_AT: 'ends_at'>
        >>> graph.get_edge(notes[2], syllables[2], EdgeType.LYRIC).type
        <EdgeType.LYRIC: 'lyric'>

        Appending continues the line:

        >>> more = graph.add_lyrics("A-men", after=syllables[-1])
        >>> graph.get_next(syllables[-1]) is more[0]
        True
        """
        syllables = parse_lyrics(lyrics) if isinstance(lyrics, str) else list(lyrics)
        if not syllables:
            if section is not None:
                raise ValueError("A LyricSection needs at least one syllable to span.")
            return syllables
        if after is not None:
            self.add_next(after, syllables[0])
        self.add_line(syllables)
        if section is not None:
            self.add_spanner(section, syllables[0], syllables[-1])
        return syllables

    def connect_lyric_to_object(self, lyric_syllable: LyricSyllable, obj: OmkObject) -> None:
        """Records that `obj` *begins* `lyric_syllable`: a LYRIC edge marks a
        syllable's onset. The notes that go on sustaining it (a melisma) get
        no edge of their own; a sung note without one continues the previous
        syllable, and a rest ends it.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> a, men = graph.add_lyrics("A-men")
        >>> graph.connect_lyric_to_object(men, d)
        >>> graph.get_edge(d, men, EdgeType.LYRIC).type
        <EdgeType.LYRIC: 'lyric'>
        """
        self.add_node(lyric_syllable)
        self.add_edge(obj, lyric_syllable, EdgeType.LYRIC)

    def zip_lyrics_to_objects(
        self, start_syllable: LyricSyllable, start_object: SequentialEvent
    ) -> None:
        """Attaches a line of syllables to a line of events, one syllable per
        syllable onset, until either line runs out.

        Walking the events from `start_object`, a syllable begins on every
        event except: a rest; anything of zero duration (a context event or
        a division, which have nothing to sing, and a grace note, sung on
        the syllable of the note it decorates; to put a syllable on one, use
        `connect_lyric_to_object`); and an event that
        lies under a binding `MarkSpanner` (`mark.binds`: a slur or a tie)
        without starting it -- those continue the syllable begun on the
        span's first note. An event that ends one binding span and starts
        another is inside the first, so it continues rather than begins.

        >>> from openmusickit.objects.marking import MarkSpanner
        >>> from openmusickit.objects.note_event import Rest
        >>> from openmusickit.systems.wsmn.scoring.symbols import slur, crescendo
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E, F, G
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e, rest, f, g = (NoteEvent(tones={C}), NoteEvent(tones={D}),
        ...                        NoteEvent(tones={E}), Rest(None),
        ...                        NoteEvent(tones={F}), NoteEvent(tones={G}))
        >>> graph.add_line([c, d, e, rest, f, g])
        >>> graph.add_spanner(MarkSpanner(mark=slur), d, e)          # d-e is a melisma
        >>> graph.add_spanner(MarkSpanner(mark=crescendo), f, g)     # a hairpin binds nothing
        >>> syllables = graph.add_lyrics("Al-le-lu-ia")
        >>> graph.zip_lyrics_to_objects(syllables[0], c)
        >>> for note in (c, d, e, rest, f, g):
        ...     sung = [str(s) for s in graph._graph.successors(note, LyricSyllable, EdgeType.LYRIC)]
        ...     print(note, sung)
        NoteEvent(tones=[TonalVector((0, 0))], duration=None) ['Al -']
        NoteEvent(tones=[TonalVector((1, 2))], duration=None) ['- le -']
        NoteEvent(tones=[TonalVector((2, 4))], duration=None) []
        Rest(duration=None) []
        NoteEvent(tones=[TonalVector((3, 5))], duration=None) ['- lu -']
        NoteEvent(tones=[TonalVector((4, 7))], duration=None) ['- ia']
        """
        syllable = start_syllable
        obj = start_object
        bound_until: SequentialEvent | None = None  # last event of the binding span we are under
        while syllable is not None and obj is not None:
            if bound_until is not None:
                if obj is bound_until:
                    bound_until = None
            elif self._begins_syllable(obj):
                self.connect_lyric_to_object(syllable, obj)
                syllable = self.get_next(syllable)
                bound_until = self._binding_span_end(obj)
            obj = self.get_next(obj)

    def _begins_syllable(self, obj: SequentialEvent) -> bool:
        """Whether a syllable can begin on `obj`, ignoring any span it is under."""
        if isinstance(obj.duration, ZeroDuration):
            return False
        if isinstance(obj, NoteEvent) and obj.is_rest:
            return False
        return True

    def _binding_span_end(self, obj: SequentialEvent) -> SequentialEvent | None:
        """The last event of a binding MarkSpanner (slur, tie) that starts at
        `obj`, or None if no such span starts here. An open span binds to
        the end of the line."""
        for spanner in self._graph.predecessors(
            obj, Marked, EdgeType.STARTS_AT, predicate=lambda node: node.mark.binds
        ):
            end = self.spanner_end(spanner)
            if end is None:
                *_, end = self.walk_line(obj)
            if end is not obj:
                return end
        return None

    def unlink_lyric_from_object(self, lyric_syllable: LyricSyllable, obj: OmkObject) -> None:
        """The inverse of `connect_lyric_to_object`: removes the LYRIC edge from `obj` to the syllable.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> a, men = graph.add_lyrics("A-men")
        >>> graph.connect_lyric_to_object(men, d)
        >>> graph.unlink_lyric_from_object(men, d)
        >>> list(graph.edges_between(d, men))
        []
        """
        self.remove_edge(self.get_edge(obj, lyric_syllable, EdgeType.LYRIC))

    def unlink_lyric_sequence(
        self, start_syllable: LyricSyllable, stop_syllable: LyricSyllable | None = None
    ) -> None:
        """Unlink a sequence of lyric syllables from their associated musical objects,
        stopping at the specified stop syllable if provided.
        If no stop syllable is provided, the sequence will be unlinked until the end.
        The syllables stay on the graph, in their NEXT line.

        >>> from openmusickit.objects.note_event import NoteEvent
        >>> from openmusickit.systems.wsmn.tonal.symbols import C, D, E
        >>> graph = OmkGraph(GraphMeta())
        >>> c, d, e = (NoteEvent(tones={t}) for t in (C, D, E))
        >>> graph.add_line([c, d, e])
        >>> a, men = graph.add_lyrics("A-men")
        >>> graph.zip_lyrics_to_objects(a, c)
        >>> len(list(graph.edges(EdgeType.LYRIC)))
        2
        >>> graph.unlink_lyric_sequence(a, stop_syllable=men)  # only "A" is unlinked
        >>> len(list(graph.edges(EdgeType.LYRIC)))
        1
        >>> graph.unlink_lyric_sequence(a)
        >>> list(graph.edges(EdgeType.LYRIC)), graph.get_next(a) is men
        ([], True)
        """
        syllable = start_syllable
        while syllable is not None:
            if syllable is stop_syllable:
                break
            next_syllable = self.get_next(syllable)
            for edge in list(self._graph.incident_edges(syllable, EdgeType.LYRIC)):
                self.remove_edge(edge)
            syllable = next_syllable


def _sign(duration: Duration) -> int | None:
    """-1, 0 or 1: which way a signed duration points, or None if it does not
    reduce to a number and so points nowhere in particular.

    A measurable duration's length is a rational, so its sign is exact and says
    nothing about the system it is measured in -- which is what lets a sync
    line's order be checked against music in another system. A duration that is
    not `Measurable` (a system whose elements do not reduce to one number) has
    no sign to compare, and nothing can be concluded from it.
    """
    if not isinstance(duration, Measurable):
        return None
    length = duration.rational_length
    return (length > 0) - (length < 0)


def _fork[T: (OmkObject, OmkEdge)](original: T, memo: dict[int, object]) -> T:
    """A copy of an object or edge with an id of its own: the same musical
    content, a new place in the score. `memo` is deepcopy's, shared across one
    fork so that values the originals share stay shared among the copies."""
    forked = copy.deepcopy(original, memo)
    forked._id = uuid4()  # deepcopy keeps the id, and the id is the one thing a fork must not share
    return forked
