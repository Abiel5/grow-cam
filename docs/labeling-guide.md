# Labeling guide

The model learns exactly what is labeled here, so apply these rules the same way every time.
The labeling tool shows this page under `?`.

## What a label means

A health label describes the plant's CURRENT state, judged by NEW growth. For every photo ask:
is the plant showing new problems, or are existing problems getting worse?

- healthy (H): new growth looks normal and nothing visible is getting worse.
- stressed (S): new symptoms, or symptoms that are spreading or getting worse.
- unsure (U): you cannot tell. These photos are left out of training, so use it freely.

Old damage that is not spreading is NOT stressed. Label it H, and press O to record the old
damage if you like.

## Signs that count as stressed

Look at the newest growth first. Any of these is S:

- New leaves discolored or spotted: yellowing, pale or spotted leaves at the top or tips, or
  a new leaf that comes in wrong.
- New leaves curling, clawing or twisted, or looking scorched or bleached.
- Drooping that lasts: branches or tops sag at a time of day when they are normally upright,
  and stay that way. Droop on its own needs two photos in a row (see "How many days").
- Spreading damage or pests: brown or yellow edges and spots larger than in the comparison
  strip, or webbing, insects or chewed leaves.

## Looks bad but is NOT stressed on its own

Label these H (add O if you want to record them), as long as new growth looks fine:

- Old tip burn or yellow edges that are not spreading.
- Lower or oldest leaves yellowing and dropping.
- Late-flower fade: older leaves yellowing as flowering finishes.
- The look right after topping or defoliation: cut stems, missing leaves, a thinner canopy.
  Judge only the new growth that follows.

## Two plants in the frame

The worst plant sets the label.

- If either plant shows a stress sign, the photo is S.
- Both plants must look fine for H.
- If one plant is hidden or you cannot judge it, use U.

## How many days

Judge each photo by the comparison strip. Do not wait for a second day.

- New symptoms or spreading against the strip: S on that photo.
- Same leaves unchanged against the strip: not stressed (H, with O if you like).
- One bad photo with nothing similar the day before or after: U, not S.
- Droop alone: S only when it shows in two photos in a row. A single drooping photo is U.

## What to ignore

Judge plant leaves only. Ignore the cords, the green tie, the fan, the tent wall, the chair
and the garage seen through the tent opening. Glare or a dark opening does not change a label.
If leaves are hidden or blown out so that you cannot judge them, use U. If the whole photo is
unusable (blurred, lens covered, dark with the lights on), use B.

## Optional extras

- Stress type, after S, keys 1 to 5: nutrient, light, heat, pest, other. Skip it if you are not
  sure of the cause. The label does not need a reason.
- Old damage (O): damage that was already there and is not changing. It is separate from
  health and does not change the health label.
- Bad photo (B): the photo cannot be judged at all. Bad photos leave the queue and are never
  used for training.
- Note (N): free text for anything worth remembering.

## Boxes

A box shows WHERE the problem is. Draw one by right-dragging on the photo, or Shift-dragging.

- Box every part that made you choose S: the leaf or patch with the new or spreading symptom.
- Draw it close around the damage, with a little leaf around it. One box per spot.
- A stress box marks the photo S by itself.
- Old damage gets its own kind of box: hold Ctrl while dragging. It is optional.
- If the stress is not in one spot (the whole plant droops), label S and draw no box.
- Right-click a box to remove it.

## Use the comparison strip

The strip under each photo shows the same time slot one, two, three and seven days earlier.
Compare the same leaf across days. Spreading or worsening means S. The same spot unchanged
means old damage.

## Whole days

D applies the label you last chose to every unlabeled photo in that light day. Use it only for
days that are clearly uniform. It never changes a photo you labeled one by one, skips bad photos
and photos that look dark, and Z undoes it. A day with a change partway through should be
labeled photo by photo.

## Dark photos

Photos taken while the lights look off (the likely dark filter) are never labeled automatically.
Check one: if the lights really were off, mark it B. The usual cause is a light timer that no
longer matches the camera's copy of the light times.

## Context data

I shows sensor readings, doses and logged events for the light day. It is hidden by default so
the first judgement is made from the photo alone. Open it when you are unsure, or after
labeling to check whether a problem lines up with something that happened.
