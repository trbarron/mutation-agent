# Case study: Cat Finder

Cat Finder is a Raspberry Pi cat detector that uses a camera, GPIO, S3 and DynamoDB. Its tests mock all of the hardware and AWS calls.

## Results

Both runs used mutmut 3.10.0 on `cat_finder.py`, with print and logging statements excluded.

| Revision | Tests | Killed | Survived | No tests | Score |
|---|---:|---:|---:|---:|---:|
| `1fde42f`, before | 39 | 202 | 258 | 4 | 43.5% |
| `55429d3`, after | 70 | 456 | 9 | 0 | 98.1% |

The refactor changed the set of possible mutants, so the two runs do not cover identical code.

## What changed

**Refactor first.** A 100-line `main()` that talked to hardware held 56% of the survivors. The hardware setup and a single capture cycle were split out of it so that each could be tested directly.

**Then test behavior at the boundaries:**

- A second detection at exactly 75% must not write a record.
- After a button press, the camera frame, S3 object and database rows must all refer to the same image.
- A failed upload must leave the local image intact.
- A processing error must release the camera request.

## The nine survivors

Manual review found no observable difference under the current contracts. They still count against the score, and they need another look if those contracts change.

| Location | Count | Why the change appears equivalent |
|---|---:|---|
| `process_detection` upload calls | 4 | If the object name is absent or `None`, the helper uses the basename of the saved path. That is already the object name. |
| `process_detection` fallback | 1 | Both `None` and an empty list take the branch that preserves the previous label. |
| `register_button` | 2 | The handler uses the edge level and ignores the GPIO number and tick. |
| `load_model` | 1 | Opening the labels file without a mode defaults to reading text. |
| `TimestampedStream.write` | 1 | The private flag is only tested for truth. Both `None` and `False` keep subsequent fragments on the same line. |

## Why triage comes before test generation

An earlier run proposed a test asserting that empty camera output raises `IndexError`. The mutant kept the previous detections instead, which was arguably the better behavior. A test for the crash would have locked the bug in.

This is why a mutant that looks better than the code becomes a question for a person, not a test.

See also the [hints file](../examples/cat_finder.md) used for this project.
