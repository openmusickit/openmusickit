# Sections and roadmaps (issues #6, #8)

Status: **built on `6-sections`, for review** (plan approved by the developer, 2026-12-17).
Branch `6-sections`.

Written for the developer, to approve,
and for the agent who builds it.

## 1. The problem

`basics.md` lists "sections without content" among valid graphs,
and a sketch often has a refrain that is known to have a chord line,
a groove and some words,
before anyone has said how they line up (#6).
The nearest things are a `LineGroup` (but that is a timing origin),
a `LyricSection` (a span over one line of syllables)
and a `Score` (the right kind of membership, but a work, not a part of one).
Workbench stands in a `LineGroup` with plain CONTAINS edges for now,
and will migrate its files when this lands.

#8 asks where a performance may begin,
and what may follow a section when it ends.

## 2. Decisions (developer, 2026-12-17)

1. **A `Section` is a `SequentialEvent`.**
   Its `duration` is `None` (as long as its music) unless a length is stated,
   such as an 8-bar intro sketched before any music exists.
2. **NEXT between Sections is play order, and may loop.**
   The roadmap is a NEXT chain of Sections;
   its head is where a performance begins.
3. **A NEXT chain never mixes Sections and other events.**
   The lines inside a section end there.
4. **Membership is like a Score's:**
   plain CONTAINS to line heads, not a timing origin.
   Lines in a section are aligned by pins and groups, as everywhere else.
5. **#8's plain case is in this work.**
   Branching, conditions and weights stay open on #8.
6. **Order is the author's choice.**
   A fixed order, including a returning chorus or a printed repeat,
   may be said unrolled (a NEXT chain, one Section node per time played)
   or with conditional successors and pass counts (one node per written section).
   Unrolled is the default when an importer reads a score
   (the MusicXML reader, once it learns control flow in plan P2).
   Conditional successors are built with #8, not in this work,
   and pass counts are one kind of condition they must support.
   Accepted cost: one piece of music can be held in two shapes,
   which `is_equivalent` does not treat as the same graph.
7. **Music heard again is held once, by containment.**
   A Section that contains another Section plays it,
   as well as its own lines.
   There is no separate reference edge:
   it is the same CONTAINS as any membership,
   so referring and nesting are one thing.
8. **Fields: `kind`, `number`, `name`,** all optional;
   `name` defaults to "<kind> <number>" when a kind is given,
   as `LyricSection`'s does.
9. **`walk_score` descends into sections.**
10. **The `omk` JSON vocabulary goes to 0.2.**
11. **No edit makes a section hold itself** (developer, during the build).
    `add_next` refuses a NEXT between Sections that would,
    and `insert_event` and `insert_line_from_list`
    leave the line as it was when any join is refused.
    A roadmap that loops is still allowed.
12. **A Section is never branched** (developer, during the build):
    `add_branch` refuses a Section as parent or head,
    as `add_next` refuses to mix them.

Display or print order may differ from play order (developer, on #6).
It is not decided here; it belongs with control flow (P2).

This supersedes the note in `_plans/completed/small-items.md`
that general Sections would follow `LyricSection`
(a `Spanner` over a run of one line).
A Section is a container in a roadmap.
`LyricSection` stays as it is,
and a lyric line spanned by one can be a member of a Section.

### What decision 7 implies

Membership points at the head of a line and means the whole line from there.
That rule, unchanged, gives these consequences:

- A Section can be contained only if it is the head of its own line.
  Music written once and heard several times
  lives in a Section *outside* the roadmap (Verse, Chorus),
  and each pass in the roadmap contains it,
  plus anything of its own (text 2, an ad-lib).
- "C2 contains C1", where C1 is partway along the roadmap, is refused
  (C1 is not a head).
  If it were allowed, it would mean "play C1 and the rest of the roadmap after it".
- If the first chorus is to hold the music itself,
  the later choruses list the same lines (shared membership)
  instead of containing it.
- A Section that contains the head of a roadmap of several Sections
  plays that roadmap during itself: a movement holding its exposition,
  development and recapitulation.
- First and second endings are unaffected.
  Each ending is a section of its own,
  and the music repeated before them is held once:
  `A1 → X → A2 → Y`, where A1 and A2 hold A (outside the roadmap).
  Repeated music of several sections is held section by section,
  or as a small roadmap of its own held whole each time.
- A repeat that stops partway through a stretch costs more nodes.
  In D.S. al Coda the first time is S → T → U
  and the time after the D.S. is S → T, then the coda.
  A small roadmap `S → T → U` cannot be held for "S through T" only,
  so S, T and U are each held outside the roadmap,
  and each pass holds the one it plays.
  The alternative, membership with a stated end (as a Stint has),
  is not needed so far.

### What decision 5 comes to

On working it through,
the plain case of #8 needs no new walk:

- where a performance begins: the head of the roadmap
  (held by the Score with `add_line_to_score`, as any line head is);
- what follows a section: `get_next`;
- the play order: `walk_line` from the head, one pass round a loop
  (a player that goes round again follows `get_next` itself);
- what sounds in a section: `section_members`, or `walk_section` for every event.

A separate play-order method would repeat `walk_line`.
The proposal is to add none, and to say so in the docs and on #8.
**Approve or overrule.**

## 3. Model

`objects/section.py`:

```python
@dataclass(kw_only=True, slots=True)
class Section(SequentialEvent):
    kind: str | None = None
    number: int | None = None
    name: str | None = None
```

`__post_init__` fills `name` from `kind` and `number`, as `LyricSection` does.
The default dataclass repr evaluates
(`Section(duration=None, kind='verse', number=2, name='verse 2')`),
so no custom repr.
The docstring explains the concept
(a part of a piece that holds lines and other sections,
in a roadmap that gives play order),
that it is not a timing origin,
and that a pass heard again contains the section it repeats.
Exported from `objects` and from `openmusickit`.

## 4. Graph

A new block, `# Sections: parts of a piece, and the roadmap through them`,
after the Score block in `graph.py`.

- `add_to_section(section, head)`:
  a plain CONTAINS from `section` to `head`.
  `head` must be the head of a line and not branched (as `add_to_group`).
  Refuses a head whose line leads back to `section`
  through the sections it holds (a containment cycle),
  including `head is section`.
  Raises `GraphError`.
- `section_members(section)`: the heads it holds, in no particular order.
- `sections_of(head)`: the Sections that hold `head`.
- `walk_section(section)`: every event of every line it holds,
  `walk_span` from each head,
  and for every Section met, the lines it holds in turn.
  Each event once, however many sections hold its line
  (a seen set, so a cycle in a file read from disk cannot loop).
- `add_next`: refuses to join a Section to a non-Section, either way round
  (`GraphError`, before anything is added).
  `add_line`, `insert_event` and `insert_line_from_list` go through it.
- `walk_score`: as now, and for every Section met,
  the lines it holds, through `walk_section`'s rule.
  Each event once.
- No change to the timing walk:
  it already passes over plain CONTAINS edges,
  and crosses a NEXT only where the duration is known,
  so a roadmap with stated lengths has relative onsets
  and one without is opaque.

The new rules are kept by the graph methods,
as the head rule for groups and scores already is.
The spec's reader rules (§10) stay structural, and gain nothing.

Docs:
the `graph` package docstring gains a **section** entry;
`Score`'s docstring mentions that a roadmap's head is a line head it can hold;
`docs/_quarto.yml` lists `objects.section`.

## 5. JSON

- A `Section` codec in `io/omk_json/core.py`:
  `duration`, `kind`, `number`, `name`.
  A `kind` with a null `name` is refused on reading,
  because the model fills the name in
  (the same rule and comment as `LyricSection`).
- `omk` version `0.1` → `0.2`:
  `CORE`, the vocabulary page, the JSON Schemas' titles and descriptions,
  the format page's examples, the `accepts` doctest,
  and `test_json_document.py`.
  `wsmn` stays at 0.1.
  The example documents are regenerated with
  `uv run python -m tests.io.omk_json.examples`.
- `docs/spec/vocabulary-omk.qmd`: the `Section` type;
  `contains` notes that a Section's edges are plain, as a Score's are.
- `docs/spec/schema/omk.schema.json`: the `Section` type.

## 6. Tests

The first tests are the docstring examples of each new method.
Then:

- `tests/graph/test_section.py`, in the manner of `test_score_graph.py`
  and `test_line_group.py`:
  - membership: members and `sections_of`;
    a head that is not a head, or is branched, is refused;
    one line held by two sections.
  - a section is not a timing origin:
    two of its lines have no relative onset until a pin joins them.
  - the roadmap: play order by `walk_line`; a loop yields one pass;
    stated durations give relative onsets along it.
  - mixed chains are refused by `add_next`, `add_line` and `insert_event`,
    both ways round, and the graph is unchanged after the refusal.
  - containment cycles are refused: itself, two steps, through a nested roadmap.
  - `walk_section`: own lines, contained sections, nested roadmaps;
    each event once.
  - `walk_score` descends; each event once;
    the existing `walk_score` tests pass unchanged.
  - the worked examples below, as fixtures:
    the strophic song (which text each verse holds, the play order)
    and the pop arrangement (rearranged by moving nodes).
  - removing a Section frees what it held.
- `tests/graph/test_graph_inverses.py`:
  section membership undone edge by edge, or by removing the node,
  as for a group.
- `tests/graph/test_graph_state_machine.py`:
  rules that add Sections, membership and roadmap NEXTs,
  and try a mixed NEXT (which must raise);
  invariants that no NEXT joins a Section to a non-Section,
  that containment has no cycle,
  and that `walk_score` yields no event twice.
- JSON: Sections, with membership and roadmaps, in `tests.strategies.any_graphs`,
  so laws L1-L4 and the schema tests cover them;
  `test_every_concrete_class_has_a_codec` and the field-coverage test
  pick the codec up by themselves;
  one test for the refused null name.

## 7. Commits

Each passes the fast set.

1. This plan.
2. `Section`, exported, with its doctests.
3. Section membership and `walk_section`, with containment cycles refused; tests.
4. `add_next` refuses mixed chains; tests.
5. `walk_score` descends into sections; tests.
6. State machine and inverse tests.
7. JSON: the codec, `omk` 0.2, spec, schema, examples, strategies; tests.
8. Docs: the `graph` package docstring, `Score`, `_quarto.yml`.

The heavy set ran at the start
(main at `a16fcda`: 4319 passed, 16:00)
and runs again at the end.
The pull request closes #6.
A comment on #8 says what its plain case now is,
and that branching, conditions (pass counts among them) and weights remain.

As built, the order changed once:
`test_every_concrete_class_has_a_codec` fails for a node type with no codec,
so the codec, spec, schema and `omk` 0.2 came with `Section` in commit 2,
and commit 7 only added Sections to `any_graphs`.

## 8. Not in this work

- Conditional successors (#8).
- Print order: repeat signs, endings, D.C. as printed (P2).
- The MusicXML reader and writer: they do not make or read Sections yet (P2).
- Ties, slurs and other spanners that cross a section boundary,
  such as a tie from the music before a repeat into both endings
  (the MusicXML reader already counts these).
  A spanner covers a run of one line, and the lines end at the boundary.
  `add_spanner` accepts such a tie,
  but a walk from its start to its end raises.
  This arises only once lines are cut at section boundaries,
  so P2 decides it before the reader unrolls repeats:
  a spanner that runs on into whatever follows in the roadmap,
  or a tie that joins two notes without covering a run.
- Whether a Section may be pinned, stacked or given a Stint.
  Nothing refuses it, and nothing here needs it decided.
  (Branching is refused: decision 12.)

## 9. Background: how repeats play out

How the two ways of saying order (decision 6)
work out for different kinds of musical organization.
This is the comparison the decisions were made from.

**Unrolled:** one Section node for each time a section is played,
chained with NEXT; the chain *is* the play order and is read directly.
**Conditional:** one Section node for each section as written;
a node may have several possible successors,
each with a condition (which pass, a cue, a game state),
and the play order is found by running the conditions.

Below, `→` is NEXT and `⇢` is a conditional successor.
Lines are the music: each is written once, whatever the model.

### Strophic song with a refrain

A hymn or folk song: one verse tune, three verse texts, a refrain after each verse.
Each text is a lyric line on the verse tune,
as the MusicXML reader already imports numbered verses.

Unrolled, shared membership:

```
V1 → C1 → V2 → C2 → V3 → C3

V1 holds  verse tune, verse chords, text 1
V2 holds  verse tune, verse chords, text 2
V3 holds  verse tune, verse chords, text 3
C1, C2, C3 each hold  refrain tune, refrain chords, refrain text
```

Each verse node says which text is sung by holding that lyric line.
Adding a bass line to the verse means adding it to V1, V2 and V3.

Unrolled, with contained sections:

```
Verse   holds  verse tune, verse chords          (not in the roadmap)
Refrain holds  refrain tune, chords, text        (not in the roadmap)

V1 → C1 → V2 → C2 → V3 → C3

V1 holds Verse and text 1
V2 holds Verse and text 2
V3 holds Verse and text 3
C1, C2, C3 each hold Refrain
```

A bass line added to Verse is in all three verses,
and "this is the verse again" is stated, which analysis can read.

Conditional:

```
Verse   holds  verse tune, verse chords, text 1, text 2, text 3
Refrain holds  refrain tune, chords, text

Verse → Refrain
Refrain ⇢ Verse   after passes 1 and 2
Refrain ⇢ end     after pass 3
```

This is the hymnal page.
The edges do not say which text is sung on which pass:
a rule has to match pass *n* to verse *n*
(the lyric line's `LyricSection.section_number`).

### Pop song arrangement

Intro, verse, chorus, verse, chorus, bridge, chorus, chorus, outro.
The last chorus adds an ad-lib vocal line.

Unrolled, with contained sections:

```
Intro → V1 → C1 → V2 → C2 → Bridge → C3 → C4 → Outro

C1, C2, C3 hold Chorus
C4 holds Chorus and the ad-lib line
```

To rearrange (swap V2 and Bridge, cut C3) is to move nodes in the roadmap,
as notes are moved in a line.
This is the Workbench case: write sections, then connect and rearrange them.

Conditional:

```
Intro → Verse → Chorus
Chorus ⇢ Verse    pass 1
Chorus ⇢ Bridge   pass 2
Chorus ⇢ Chorus   pass 3
Chorus ⇢ Outro    pass 4
Bridge → Chorus
```

To rearrange is to rewrite pass numbers.
The ad-lib line, sung on pass 4 only,
needs a condition on *membership*, not only on edges.

### Printed repeats: endings, and D.C.

A binary dance tune.
The page: `||: A  [1. x :||  [2. y  ||: B :||`.
Played: A x A y B B.

Unrolled, with contained sections:

```
A1 → X → A2 → Y → B1 → B2

A1 and A2 hold A; B1 and B2 hold B   (A and B not in the roadmap)
```

The repeat signs and endings are not in the graph.
A writer sees "A, then x, then A again, then y" and can print them;
a source's own choice to print it that way is print order (P2).
An importer unrolls, and each part's line is cut at every section boundary.

Conditional:

```
A ⇢ x   pass 1
A ⇢ y   pass 2
x → A
y → B
B ⇢ B   pass 1
B ⇢ end pass 2
```

This matches the page one to one, and a MusicXML round trip is direct.
Reading the play order means counting passes for each repeat.

Minuet and trio.
The page: `||: M1 :||: M2 :||  ||: T1 :||: T2 :||  Minuet D.C.`,
and by convention the repeats are not taken after the D.C.
Played: M1 M1 M2 M2 T1 T1 T2 T2 M1 M2.

Unrolled: ten Section nodes in the roadmap,
the music of four sections held once. Long, and exact.

Conditional:
M1 ⇢ M1 on the first pass, otherwise ⇢ M2;
M2 ⇢ M2 on the first pass, then ⇢ T1 before the D.C. and ⇢ end after it;
T2 ⇢ M1 (the D.C.).
"Before or after the D.C." is state for the whole piece,
not a count for one section,
and "no repeats after the D.C." is a convention that has to be written as a rule.

### Rondo

A B A C A.

```
Unrolled:     A1 → B → A2 → C → A3       (A1, A2, A3 hold A)

Conditional:  A ⇢ B  pass 1
              A ⇢ C  pass 2
              A ⇢ end pass 3
              B → A,  C → A
```

The unrolled roadmap reads as the form does.

### Open repeats: solos, vamp until cue

A jazz head arrangement:
the head, then solos over the changes for as many choruses as the band decides,
then the head again on a cue.

Unrolled cannot say this in advance:
nobody knows how many solo choruses there will be.
A loop `Solos → Solos` is allowed, but has no way out,
because a Section has one NEXT.

Conditional:

```
Head → Solos
Solos ⇢ Solos     again
Solos ⇢ Head out  on cue
```

This needs #8's "may be followed by".
After a performance, what was played can be written down unrolled (a transcription).

### Cycles: a gamelan gongan

A cycle loops until the drummer signals the ending.
The loop itself is a NEXT cycle, which is allowed;
the way out is a signal, so it is conditional:

```
Gongan ⇢ Gongan   again
Gongan ⇢ Ending   on signal
```

### Branching: game music

A, then B or C, depending on the game state.
Only conditional successors can say it
(#8; state-driven transitions are OMK Ludo).

### Where each strains

Unrolled:

- The play order is the roadmap; nothing has to be run to read it.
- Rearranging is moving nodes.
- Each pass holds what differs on that pass (text 2, the ad-lib line).
- Repeat signs, endings and D.C. are not in the graph:
  a writer derives them, or P2 keeps the source's printed choice.
- Long for printed forms with nested repeats (minuet and trio: ten nodes).
- Cannot say an order that is not fixed: open repeats, cues, choices, state.

Conditional:

- Matches the printed page one to one.
- Reading the play order means running rules:
  pass counters, "verse *n* on pass *n*", "no repeats after the D.C.".
- Content that changes by pass (texts, the ad-lib line)
  needs conditions on membership too.
- Says open orders (cues, choices, state), which unrolling cannot.
