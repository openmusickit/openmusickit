=======
History
=======

0.2.1 (2026-12-17)
------------------

* A reader accepts an earlier minor version of a vocabulary at major 0 too,
  so 0.2.1 reads what 0.1.0 wrote.
  A minor version only adds to the one before, and a change that is not an addition
  raises the major version, before 1.0 as after (format specification, §6.3).


0.2.0 (2026-12-17)
------------------

* Sections and roadmaps.
  A `Section` is a part of a piece (a verse, a refrain, an exposition),
  holding the heads of the lines that sound in it;
  sections joined by NEXT are a roadmap, in play order, and it may loop.
  `OmkGraph.add_to_section`, `section_members`, `sections_of` and `walk_section`;
  `walk_score` descends into sections.
* omk vocabulary 0.2: `Section` nodes in OMK JSON.
  Documents written at vocabulary 0.1 are not read.
* Changes to `main` go through a pull request with a required fast test check.


0.1.0 (2026-11-05)
------------------

* First working release.


0.0.1 (2022-01-31)
------------------

* Skeleton release on PyPI.
