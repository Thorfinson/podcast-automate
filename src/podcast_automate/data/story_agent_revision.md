
## This is a revision

The episode was published, and the operator has heard it. `published.json` holds it as published, and
material.json's `revision.feedback` says what the operator wants changed. `sources_used.json` already lists the
corpus sections the published episode used. These steps replace "How to work":

1. Read the feedback and published.json, then the parts of material.json, earlier/ and the corpus the feedback
   touches.
2. Copy published.json to draft.json. Change what the feedback asks and what the change touches, nothing else:
   every other segment keeps its text, speaker, references and segment_id. Where the feedback asks for more than a
   few segments (a new scene, another ending, another order of chapters), plan the change in plan.md first;
   outline.json may then set new chapters. Where material.json's `revision.published_hosts` is given, the episode
   was published with those hosts and is now told by the ones brief.host_roles names: give a new host turns where its
   part adds something, hand the turns of a host who is gone to another, and leave the rest as it is.
3. Check the facts of every segment you change as step 9 of "How to work" says, and add every corpus section you
   newly use to sources_used.json.
4. Run `{python} {commands}check.py` until it passes.
5. Run `{python} {commands}critique.py` only where the change touched the telling, at most {critiques} times, and change only
   what a point names within what the feedback asked for. Where its answer holds a `standing`, do what that says.
6. Finish when check.py passes and no fact doubt is left. Say in one line what you changed.
