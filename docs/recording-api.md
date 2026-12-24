# The recording: how a dataset was made

Two inputs say how an array dataset came to be.

- `recordedWith` is what was there: a light path with every part and every way the light could go,
  an MR scanner, an electron microscope, a CT scanner or an electrophysiology rig. It says nothing
  about how anything was set.
- `recording` is what happened, as a tree of blocks. With `startedAt`, `endedAt`, and in `stated`
  what the machine claims that is no part's setting, such as a dose.

## It is a record, not a program

The recording has loops, nested blocks and values that follow an axis, so it looks like a small
programming language. It is not one, and it does not become one:

| | A program | The recording |
| --- | --- | --- |
| says | what to do | what happened |
| values | can be unknown until it runs | are all known, and written out |
| variables, conditions, calls | needs them | has none |
| to read it | you run it | you look it up |

"What was the laser power in frame 13?" is answered by finding the hold around frame 13. Nothing has
to be evaluated first, and every client can do it: `recordingAt` on the server, orkestrator on its own.

So, when something seems to be missing:

- **A value that depends on another** ("two microns above what autofocus found") is written down as the
  value it had. That also says where the stage really was, and not where it should have been.
- **The same blocks in several places** are repeated by a `LOOP`. What repeats irregularly is built in the
  language that writes the recording: a function or a variable in Python, whose result is sent.
- **A decision** ("if a cell was found, zoom in") is not recorded as one. What was then done is.
- **A plan to be run again**, with variables, is a different thing. It belongs to whatever makes
  recordings, such as an Arkitekt workflow. A dataset knows the task it was created through.

The rule: *what you would have to run to understand does not belong in the recording.*

## The blocks

| Block | Says |
| --- | --- |
| `LOOP` | What is in it was repeated: over axes of the dataset, or a number of times the data does not show |
| `HOLD` | These settings were kept while everything in it ran, or for a `duration` |
| `READ` | A detector made data |
| `BLOCK` | These belong together, one after the other or at the same time |
| `ROUTINE` | This is how something was gone about: an autofocus, a shim, a seal test |

What nobody mentions is not known. It is never taken to have been off, and an order nobody stated is
`UNKNOWN`.

Several reads that became one value say so with `combined` on the block around them. Only what was done
before the data was there counts: what was calculated from it later is a dataset of its own.

## Routines are descriptions

A `ROUTINE` has a `name`, the `parts` that took part, and, where they are known, a `description`, what it
`found`, how long it took and its steps.

```graphql
{
  kind: ROUTINE
  name: "Autofocus"
  parts: ["stage", "autofocus"]
  description: "Searched 10 µm, on the first channel"
  found: [{ kind: STAGE, part: "stage", z: { kind: CONSTANT, quantity: "909.711 um" } }]
}
```

- **Nothing is worked out from it.** What it found is not what was set afterwards: an offset may have been
  added, or a stack taken around it. Only a `HOLD` says how a part was set. What its steps read is not in
  the dataset, and what they lit is not in `recordingAt`.
- **It takes at least one part**, and `parts` names everything its `found` and its steps mention. What no
  part of the instrument did, such as a drug added by hand, is not in a recording.
- **It ran.** A file that has an autofocus planned does not say that it happened.
- **What comes after it** began when it says, with `at`. The time a routine took is not added up.

What is no routine:

| What happened | Where it goes |
| --- | --- |
| A focus lock that was always on | a `HOLD` |
| Bleaching | a `HOLD` of the laser |
| Repetitions that made no data, as MR dummy scans | turns of the loop |
| A scout image, a flat field | a dataset of its own |
| Drift corrected afterwards | a derived dataset |

## The same for every instrument

Whoever knows how a microscope is recorded knows the others. The blocks, the values and the rules above
are the same, and there is only one question to ask of an instrument: which part does what.

| | Light path | Electron microscope | CT | Electrophysiology rig | MR |
| --- | --- | --- | --- | --- | --- |
| The parts | `elements` | `hardware.components` | `hardware.components` | `hardware.components` | `hardware.components` and the steps of `sequence` |
| What it probes with | `LASER`, `LAMP` | `SOURCE`, `ION_COLUMN` | `TUBE` | `STIMULATOR`, or the clamp of a `HEADSTAGE` or `AMPLIFIER` | an `EXCITE`, `REFOCUS` or `PREPARE` step |
| What moves or shapes that | `SCANNER`, `FILTER`, `MODULATOR` … | `LENS`, `APERTURE`, `ENERGY_FILTER` … | `GANTRY`, `FILTER` | | a `DIFFUSE` or `SPOIL` step |
| Where the sample is | `STAGE`, `SAMPLE` | `STAGE`, the `specimen` | `TABLE` | `BATH` | |
| What makes data (`READ`) | `DETECTOR`, `CCD` | `DETECTOR` | `DETECTOR` | `ELECTRODE`, `HEADSTAGE`, `AMPLIFIER` | a `READ` step, or a receiving `COIL` |
| A `ROUTINE` of it | autofocus | eucentric height, coma alignment | air calibration | seal test | shim, frequency adjustment |

The kind of a part's settings is the kind of the part, with the instrument before it: a `TUBE` takes
`CT_TUBE`. The light path has no prefix, and neither has `CUSTOM` anywhere.

**MR differs in one thing.** Its settings are not held on the scanner's parts but on the steps of the
sequence: a flip angle is a setting of the `EXCITE` step, where a laser's power is one of the laser. The
steps are named in `recordedWith`, and the recording says when each was played. In MR `at` is also the
middle of a pulse or an echo, since that is what TE and TI are counted to.
