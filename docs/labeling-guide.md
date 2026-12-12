# Labeling guide

**Status: draft.** The definition of "stressed" below follows the decisions made so far. The
sections marked *To decide* must be finished before the first real labels are made, because the
model learns exactly what is labeled here.

The labeling tool shows this page under `?`.

## What a label means

A health label describes the plant's **current state, judged by new growth**. The question for
every photo is: *is the plant showing new problems, or are existing problems getting worse?*

| Label | Key | Use it when |
|---|---|---|
| `healthy` | `H` | New growth looks normal, and nothing visible is getting worse |
| `stressed` | `S` | There are new symptoms, or symptoms that are spreading or getting worse |
| `unsure` | `U` | You cannot tell. These photos are left out of training, so use this freely |

Old damage that is **not spreading** is not stressed. For example, leaf-tip burn from a problem
that has since been fixed belongs under `healthy`, with the **old damage** mark (`O`) if you want
to record it.

### Optional extras

- **Stress type** (after `S`, press `1` to `5`): `nutrient`, `light`, `heat`, `pest`, `other`.
  Skip it if you are not sure of the cause. The label does not need a reason.
- **Old damage** (`O`): damage that was already there and is not changing. It is separate from
  health and does not change the health label.
- **Bad photo** (`B`): the photo cannot be judged at all (blurred, lens covered, dark with the
  lights on, an arm in the way). Bad photos leave the queue and are never used for training.
- **Note** (`N`): free text for anything worth remembering.

## Use the comparison strip

The strip under each photo shows the same time slot one, two, three and seven days earlier.
That is how you tell new damage from old: compare the same leaf across days. Spreading or
worsening between days means `stressed`. The same spot unchanged means old damage.

## Whole days

`D` applies the label you last chose to every unlabeled photo in that light day. Use it only
for days that are clearly uniform. It never changes a photo you labeled one by one, skips bad
photos and photos that look dark, and `Z` undoes it. A day with a change partway through should
be labeled photo by photo.

## Dark photos

Photos taken while the lights look off (`likely dark` filter) are never labeled automatically.
Check one: if the lights really were off, mark it `B`. The usual cause is a light timer that no
longer matches the camera's copy of the light times.

## Context data

`I` shows sensor readings, doses and logged events for the light day. It is hidden by default so
that the first judgement is made from the photo alone. Open it when you are unsure, or after
labeling to check whether a problem lines up with something that happened.

## To decide before labeling starts

These are for the operator to answer, and the answers replace this section.

1. **Which signs count as stressed?** List what you look for (for example: new-growth leaves
   curling, yellowing or spotting on new leaves, drooping that persists after watering time,
   pest damage that is spreading).
2. **What looks bad but is normal?** For example: late-flower fade, clones drooping after a
   move, old tip burn, lower-leaf yellowing from natural aging, effects of defoliation or
   topping.
3. **Two plants are in frame** (same strain, one smaller). The labeling rule for photos has not
   been decided: one label per photo for the worse plant, for the whole frame, or something else.
4. **How many days of a problem before `stressed`?** For example whether a single day of
   drooping counts.
5. **What to do about the hanging cords and the tent opening visible in the frame**, if
   anything. They affect brightness measurements, not labels.
