# The recording: how a dataset was made

Two inputs say how an array dataset came to be.

- `recordedWith` is what was there: one instrument, as its parts and what goes between them. It says
  nothing about how anything was set.
- `recording` is what happened, as a tree of blocks. With `startedAt`, `endedAt`, and in `stated`
  what the machine says it all came to, such as a dose.

Both are about the instrument, and only about it. What was measured is said once, by the specimen that
`measures` the dataset.

## One instrument, whatever goes through it

A microscope, an MR scanner, an electron microscope, a CT scanner and a patch-clamp rig are all told the
same way: a list of `elements`, and `edges` that say what goes from one to the next.

```graphql
mutation {
  createInstrument(input: {
    name: "Widefield 1"
    elements: [
      { kind: LASER, id: "blue", nominal: { wavelength: "488 nm" } }
      { kind: BEAM_SPLITTER, id: "dichroic" }
      { kind: OBJECTIVE, id: "objective", nominal: { magnification: 60, numericalAperture: 1.4 } }
      { kind: STAGE, id: "stage", holds: ["sample"] }
      { kind: SAMPLE, id: "sample" }
      { kind: CAMERA, id: "camera" }
    ]
    edges: [
      { kind: LIGHT, source: "blue", target: "dichroic", roles: [EXCITATION] }
      { kind: LIGHT, source: "dichroic", target: "objective", roles: [EXCITATION], via: REFLECTED }
      { kind: LIGHT, source: "objective", target: "sample", roles: [EXCITATION] }
      { kind: LIGHT, source: "sample", target: "objective", roles: [EMISSION] }
      { kind: LIGHT, source: "objective", target: "dichroic", roles: [EMISSION] }
      { kind: LIGHT, source: "dichroic", target: "camera", roles: [EMISSION], via: TRANSMITTED }
      { kind: WIRE, source: "camera", target: "blue" }      # the camera switches the laser
    ]
  }) { id }
}
```

Datasets then name it, `recordedWith: { instrument: "12" }`, or say its `elements` and `edges` themselves.
Both come to the same: an instrument is stored once, so parts that were told before are the instrument that
is there already. It never changes. A dataset that was given the wrong one is given another.

| `kind` of an edge | What goes along it | Leaves | Enters |
| --- | --- | --- | --- |
| `LIGHT` | light, with its `roles` | `LASER`, `LAMP`, the sample | all optics, `CAMERA`, `DETECTOR`, the sample |
| `ELECTRON` | an electron beam | `ELECTRON_SOURCE`, the sample | `ELECTRON_LENS`, `APERTURE`, `CORRECTOR` …, `CAMERA`, `DETECTOR` |
| `ION` | an ion beam | `ION_COLUMN` | the sample |
| `XRAY` | X-rays | `XRAY_TUBE`, the sample | `FILTER`, `APERTURE`, `DETECTOR`, the sample |
| `RADIO` | radio waves | a `COIL`, the sample | the sample, a `COIL` |
| `FIELD` | a magnetic field | `MAGNET`, `GRADIENT`, `SHIM` | the sample |
| `WIRE` | an electric signal: what an electrode picked up, or a trigger | anything | anything |

- **An edge its ends cannot have is refused**: light into a coil, a wire from a camera to the sample. `CUSTOM`
  takes and sends anything.
- **The sample is an element** of its own, and edges go to it. What it is on or in `holds` it: a `STAGE`, a
  `BATH`, a `GANTRY`, one in the other. The gantry of a CT also holds the tube and the detector.
- **The parts of a changer** are listed like all others, and its `slots` name them. Edges name the changer.
- **Between a coil and the sample one edge is enough**, either way around.
- **A kind says what a part is, not which machine it is in.** The table of a scanner is a `STAGE`, and what
  runs a scanner or an electron microscope as a whole is its `CONSOLE`.

So a microscope in the bore of an MR scanner is one instrument, whose light and radio waves meet in one
sample. What each of them made is a dataset of its own. Both name the instrument, and with the same
`startedAt` their recordings are on one clock.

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

## Three kinds of facts, three places

| | Says | Goes to | Examples |
| --- | --- | --- | --- |
| What the instrument did | how a part was set, and when | `settings` of a `HOLD` or a `READ` | laser power, lens current, coil voltage, gradient strength, stage temperature |
| What the machine says that came to | a result, which would have to be worked out | `stated` | flip angle, b-value, magnification, defocus, pitch, dose, pixel size |
| What was measured | what the sample is, and was given | the specimen that `measures` the dataset | the cell line, the staining, a contrast agent, a cell's capacitance |

**A part says only what it did itself.** A coil has a voltage and a duration, and no flip angle. A lens has
a current, and no magnification.

**What dims a laser is a part of its own.** A white light laser that ran at 85 %, of which an AOTF let 2 %
through, is a `LASER` with `intensity: 0.85` and a `MODULATOR` with `transmission: 0.02`. An AOTF does that to
every line on its own, so it is one `MODULATOR` per line. A laser that says nothing of its output is named
without settings: it was on.

**`stated` stands where it holds.** On the `HOLD` or the `READ` it came of, or on the whole recording. So a
spin echo's 90° and 180° each stand on their own pulse:

```graphql
do: [
  { kind: HOLD, role: EXCITATION, settings: [{ kind: COIL, part: "body" }]
    stated: [{ kind: FLIP_ANGLE, part: "body", value: { kind: CONSTANT, quantity: "90 deg" } }] }
  { kind: HOLD, role: REFOCUSING, settings: [{ kind: COIL, part: "body" }]
    stated: [{ kind: FLIP_ANGLE, part: "body", value: { kind: CONSTANT, quantity: "180 deg" } }] }
]
```

- **Many files only know the result.** Then the hold names the part, has no setting, and has the result in
  `stated`. That is all anybody knows.
- **The nearest to the read wins**, as for settings. `recordingAt` answers with both: `held` and `stated`.
- **Two at once are refused**, as for settings: a coil has one flip angle at a time.
- **A `PIXEL_SIZE` or a `PINHOLE_AIRY`** is what `imaging` is calculated with. One that is `knownBy: MEASURED`
  wins over what the light path comes to; any other only fills a gap. They are of a detector and of a
  pinhole, and refused of anything else.
- **The `SAMPLE`** is where things went to. It has an id, and no name and no settings. What was
  kept around it, such as 37 °C, is the stage's.

## How it is known, and why

Any value can say how it is known, with `knownBy`, and why, with `reason`:

| `knownBy` | Means | `reason` |
| --- | --- | --- |
| `SET` | the instrument was told so | if there is something to say |
| `MEASURED` | a sensor read it | if there is something to say |
| `INFERRED` | it was worked out from other values in the file | needed: from which |
| `ASSUMED` | it was taken from elsewhere | needed: from where |
| left out | nobody said | none |

```graphql
every: { kind: CONSTANT, quantity: "25 ns", knownBy: INFERRED, reason: "one over the 40 MHz the pulse picker passed" }
```

What a part is has the same, in a list beside its values. What `basis` does not name, the part or its maker
says:

```graphql
{ kind: LASER, id: "sted-775"
  nominal: { wavelength: "775 nm", pulseWidth: "650 ps"
             basis: [{ of: "pulseWidth", knownBy: ASSUMED, reason: "the maker's application note, not this laser's data sheet" }] } }
```

Three rules hold for what is `ASSUMED`:

- **It never wins.** Inside a `HOLD`, or a dataset, that says a value for sure, assuming another is refused.
  On a part it fills a gap and replaces nothing, unless a person says so.
- **It is passed on.** A `SUM` is as sure as its least sure value. What `imaging` calculates from an assumption
  lists it in `missing`, and comes after everything that was stated.
- **It is shown.** `recordingAt` answers with `knownBy` and `reason`.

Assume only with a source for exactly this part. Without one, leave the value out: not known is an answer too.

## The blocks

| Block | Says |
| --- | --- |
| `LOOP` | What is in it was repeated: over axes, or a number of times the data does not show. `triggeredBy` names what each turn waited for |
| `HOLD` | These settings were kept while everything in it ran, or for a time: its `duration`, if anybody said. Its `role` says what for |
| `READ` | A detector made data |
| `BLOCK` | These belong together, one after the other or at the same time |
| `RECONSTRUCTION` | Axes of the dataset were calculated from what was read in here |
| `ROUTINE` | Something worked by itself: once, as an autofocus, or while everything in it ran, as a focus lock |

What nobody mentions is not known. It is never taken to have been off, and an order nobody stated is
`UNKNOWN`.

Several reads that became one value say so with `combined` on the block around them. Only what was done
before the data was there counts: what was calculated from it later is a dataset of its own.

## Three ways an axis is made

| An axis | How it is said | Example |
| --- | --- | --- |
| was gone through | `LOOP` `over` it | the `t` of a time series, the `y` and `x` of a confocal |
| was made at once | `READ` `gives` it, or a position of it with `into` | the `y` and `x` of a camera, its channel |
| was calculated | `RECONSTRUCTION`, one of whose `axes` `becomes` it | the `y` and `x` of an MR image |

An axis is made in one of these ways, and not in two. Most data needs no `RECONSTRUCTION`: a value is
of the read that made it. It is for data of which **no value is of one read alone**, because what was
read is gone and only what was calculated from it was kept.

What was read has axes of its own, and they have names, sizes and an order that the dataset does not
have. They are known in the blocks inside the `RECONSTRUCTION` and nowhere else: loops run over them,
reads make them, and values follow them. Inside, the axes they became are not there. The rest of the
dataset's axes are as always, inside it and around it.

| | `axes` of the `RECONSTRUCTION` | `becomes` | `by` |
| --- | --- | --- | --- |
| MR, line by line | `ky`, `kx` | `y`, `x` | `FOURIER` |
| MR, radial | `spoke`, `sample` | `y` and `x` each | `FOURIER` |
| MR, flow | `flow` | `c` | `DIFFERENCE` |
| CT | `projection`, `column` | `y` and `x` each | `PROJECTION` |
| SIM | `angle`, `phase`, `row`, `column` | `y`, `x` | `FOURIER` |
| A rotating sample | `angle`, `column` | `z` and `x` each | `PROJECTION` |
| Airyscan | `element`, `line`, `pixel` | `y`, `x` | `REASSIGNMENT` |
| Unmixed spectra | `band` | `c` | `UNMIXING` |
| Single molecules | `frame`, `row`, `column` | `y`, `x` | `LOCALIZATION` |

A structured illumination image, from 15 pictures of a camera:

```graphql
{
  kind: RECONSTRUCTION
  axes: [
    { name: "angle", size: 3, becomes: ["y", "x"], by: FOURIER }
    { name: "phase", size: 5, becomes: ["y", "x"], by: FOURIER }
    { name: "row", size: 1024, becomes: ["y"], by: FOURIER }
    { name: "column", size: 1024, becomes: ["x"], by: FOURIER }
  ]
  do: [{
    kind: LOOP, over: [{ axis: "angle" }, { axis: "phase" }]
    do: [{
      kind: HOLD
      settings: [
        { kind: LASER, part: "blue", power: { kind: CONSTANT, quantity: "5 mW" } }
        { kind: MODULATOR, part: "grating"
          angle: { kind: LIST, axes: ["angle"], numbers: [0, 60, 120], unit: "deg" }
          phase: { kind: LINEAR, axis: "phase", start: "0 deg", step: "72 deg" } }
      ]
      do: [{ kind: READ, part: "camera", gives: ["row", "column"] }]
    }]
  }]
}
```

- **Whoever has what was read** uploads that. Then `ky` or `angle` is an axis of the dataset like any
  other, no `RECONSTRUCTION` is needed, and the image is a dataset derived from it.
- **`recordingAt`** says which axes were `calculated`. What follows a raw axis is not one value for a
  pixel, so it `needs` that axis. Asked for `{ name: "angle", value: 1 }` as well, it answers for that
  read.
- **A `size` nobody knows** is left out. Loops can still run over the axis, but values cannot follow it.
- **`centerIndex`** is the turn that read the middle of the frequencies. The middle decides the
  contrast, so it is the read that `untilRead` counts to.

## Once, or meanwhile

A `HOLD` and a `ROUTINE` both last while what is in their `do` runs. With nothing in it, it happened once.

| | nothing in `do` | blocks in `do` |
| --- | --- | --- |
| `HOLD` | a pulse, a bleach, a flash | the laser stayed at 5 mW during all of it |
| `ROUTINE` | an autofocus, a shim, a seal test | a focus lock, a temperature control |

To run before every frame, it stands in the loop, next to the read. To keep running, it stands around the
loop.

There is no block for "from now on": *set the laser, then read, then read* is a `HOLD` around both reads. So
what was so for a read is always found around it, and nobody has to run through what came before.

## Routines are descriptions

A `ROUTINE` has a `name`, the `parts` that took part, and, where they are known, a `description`, what it
`found`, how long it took and its `steps`.

```graphql
{
  kind: ROUTINE
  name: "Autofocus"
  parts: ["stage", "autofocus"]
  description: "Searched 10 µm, on the first channel"
  found: [{ kind: STAGE, part: "stage", z: { kind: CONSTANT, quantity: "909.711 um" } }]
}
```

One that kept running has what ran in its `do`. Where it kept a part is a `HOLD`, as it always is: the
routine says what worked by itself, the hold how the part was set. So whoever asks where the stage was for
a frame is told.

```graphql
{
  kind: ROUTINE
  name: "Focus lock"
  parts: ["stage", "autofocus"]
  do: [{
    kind: HOLD
    settings: [{ kind: STAGE, part: "stage"
                 z: { kind: LIST, axes: ["t"], numbers: [909.7, 909.9, 910.2], unit: "um" } }]
    do: [{ kind: LOOP, over: [{ axis: "t" }], do: [{ kind: READ, part: "camera", gives: ["y", "x"] }] }]
  }]
}
```

- **`do` is what ran meanwhile, `steps` is how it worked.** A read in `do` made data like any other, and what
  was held there was held: every answer is the same as without the `ROUTINE` around it. What its `steps` read
  is not in the dataset, and what they lit is not in `recordingAt`. A `BLOCK` of steps says their order.
- **Nothing is worked out from what it did.** What it found is not what was set afterwards: an offset may have
  been added, or a stack taken around it. Only a `HOLD` says how a part was set.
- **It takes at least one part**, and `parts` names everything its `found` and its `steps` mention, not what is
  in its `do`. What no part of the instrument did, such as a drug added by hand, is not in a recording.
- **It ran.** A file that has an autofocus planned does not say that it happened.
- **What comes after one that ran once** began when it says, with `at`. The time a routine took is not added
  up.

What is no routine:

| What happened | Where it goes |
| --- | --- |
| A part that was only switched on, or set | a `HOLD` |
| Bleaching | a `HOLD` of the laser. Which spot it hit is a region on the dataset |
| Repetitions that made no data, as MR dummy scans | turns of the loop |
| A scout image, a flat field | a dataset of its own |
| Drift corrected afterwards | a derived dataset |

## Tables

Some detectors make no image. An event camera, or a photon counter, says of every event when and where it
was, and that is a table: a row per event. `createTableDataset` takes `recordedWith`, `recording`,
`startedAt`, `endedAt` and `stated` like `createArrayDataset` does, and `stateTableRecording` says them
later.

The question is who decided the times:

| Who | The data | How `t` is said |
| --- | --- | --- |
| The instrument, frame by frame | an image | a `LOOP` over `t` |
| The light, event by event | a table with a `t` column | the `READ` `gives` it |

An event camera behind a constant light, with the columns `t` (in µs), `y`, `x` and `brighter`:

```graphql
{
  kind: HOLD
  settings: [{ kind: LASER, part: "blue", power: { kind: CONSTANT, quantity: "2 mW" } }]
  do: [{ kind: READ, part: "camera", gives: ["t", "y", "x"], duration: { kind: CONSTANT, quantity: "10 s" } }]
}
```

Its axes are the coordinate columns, those with an `axisType`. Every other column, as `brighter` here or
the arrival time of a photon after its pulse, is a value and needs no block.

- **A column whose values were measured is no position.** It has a unit, or its numbers are not whole. A read
  `gives` it. No loop runs over it, no value follows it, and `recordingAt` is not asked for it: the row
  says it itself.
- **Nobody knows how many positions the other columns have**, as rows without an event are not there. A loop
  that did end says so: `over: [{ axis: "y", stop: 512 }]`. Without it, a value cannot be listed along `y`.
- **Events that were counted into frames** are an image again, and its `t` was gone through.
- **A sparse dataset has no recording.** It is objects by features, as cells by genes, and was computed. Data
  that is mostly zeros because little happened is a table of what did happen.

## Finding datasets by it

`arrayDatasets` and `tableDatasets` have a filter `read`: what was so while a dataset was read.

```graphql
query {
  arrayDatasets(filters: { read: {
    parts: [
      { kind: LASER, wavelength: { min: "556 nm", max: "566 nm" }, power: { min: "5 mW" } }
      { kind: OBJECTIVE, numericalAperture: { min: 1.3 } }
    ]
    without: [{ kind: PINHOLE }]
    stated: [{ kind: PIXEL_SIZE, number: { max: "100 nm" } }]
    duration: { max: "50 ms" }
  } }) { id name }
}
```

- **Everything in one `read` is true of the same readout.** A dataset with a violet laser in one channel and a
  green filter in another is not one with both. For two different reads, join two filters with `AND`.
- **Everything in one part is true of the same part**: this laser, at that power.
- **A kind has the filters it has settings and nominal values for.** How a part was set counts. Where nobody
  said, what it is sold as does.
- **A part that did nothing was not there**: a source at zero power, what was out of the beam or in another
  slot, a filter on the way to another detector.
- **What varied is found by any of it.** Up to 32 different values are kept one by one: powers of 2 and 10 mW
  are not found at 5. More are kept as their range.
- **Pulses and gradients before a read count for it**, as they made its contrast. Light before it only does
  when nothing was lit during it: a flash. A bleaching pulse is another turn.
- **Named settings and `OTHER` claims** are found by their exact name. A number with a unit only finds what
  measures the same.
- **`without` is what nobody mentions**: a recording that says nothing of a pinhole is one without.
- **A dataset without a recording is never found.** Nobody said how it was made.

The filter reads a flat list beside each recording (`RecordedValue`), written with it. The recording is the
truth: `index_recordings --all` makes every list again, and has to be run when what is searched changes
(`recordkit/search.py`).

## The same for every instrument

Whoever knows how a microscope is recorded knows the others. The blocks, the values and the rules above
are the same, and there is only one question to ask of an instrument: which part does what.

| | Light microscope | Electron microscope | CT | Electrophysiology rig | MR scanner |
| --- | --- | --- | --- | --- | --- |
| What it probes with | `LASER`, `LAMP` | `ELECTRON_SOURCE`, `ION_COLUMN` | `XRAY_TUBE` | `STIMULATOR`, or the clamp of a `HEADSTAGE` or `AMPLIFIER` | a `COIL` that transmits |
| What moves or shapes that | `SCANNER`, `FILTER`, `MODULATOR` … | `ELECTRON_LENS`, `APERTURE`, `ENERGY_FILTER` … | `GANTRY`, `FILTER` | | `GRADIENT`, `SHIM` |
| Where the sample is | `STAGE` | `STAGE` | `STAGE` | `BATH` | `STAGE` |
| What makes data (`READ`) | `DETECTOR`, `CAMERA` | `DETECTOR`, `CAMERA` | `DETECTOR` | `ELECTRODE`, `HEADSTAGE`, `AMPLIFIER` | a `COIL` that receives |
| Its `ACQUISITION_MODE` | | TEM, STEM, SEM | axial, spiral | | |
| A `ROUTINE` of it | autofocus | eucentric height, coma alignment | air calibration | seal test | shim, frequency adjustment |

The kind of a part's settings is the kind of the part.

### An MR scan, for who knows a microscope

The coil that transmits is the laser, the coil that receives is the camera, and a pulse is the laser
being on for a moment. As with light, the `role` of a hold says what it was for.

| Microscope | MR scanner |
| --- | --- |
| `HOLD` of a `LASER` with its `power`, `role: EXCITATION` | `HOLD` of a `COIL`, its `FLIP_ANGLE` in `stated`, `role: EXCITATION` |
| the same with `role: DEPLETION` | the same with `role: REFOCUSING`, `INVERSION`, `FAT_SUPPRESSION` … |
| `HOLD` of a `MODULATOR` | `HOLD` of a `GRADIENT` with its `strength`, its `B_VALUE` in `stated`, `role: DIFFUSION` |
| `READ` of a `CAMERA`, its `duration` the exposure | `READ` of a `COIL`, its `at` the echo time |
| `LOOP` over `t` with `every` | `LOOP` with `every`, the repetition time |

What an MR scanner reads is no pixel but a line of frequencies, so its reads are in a
`RECONSTRUCTION`. An inversion-prepared volume (MPRAGE):

```graphql
{
  kind: RECONSTRUCTION, how: IN_TURN, method: "GRAPPA"
  axes: [
    { name: "ky", size: 256, becomes: ["y"], by: FOURIER, acceleration: 2 }
    { name: "kz", size: 176, becomes: ["z"], by: FOURIER, centerIndex: 88 }
    { name: "kx", size: 512, becomes: ["x"], by: FOURIER, oversampling: 2 }
  ]
  do: [{
    kind: LOOP, over: [{ axis: "ky" }], every: { kind: CONSTANT, quantity: "2.3 s" }   # TR
    how: IN_TURN
    do: [
      { kind: HOLD, role: INVERSION, at: { kind: CONSTANT, quantity: "0 ms" }
        settings: [{ kind: COIL, part: "body" }] }
      { kind: LOOP, over: [{ axis: "kz" }], how: IN_TURN
        at: { kind: CONSTANT, quantity: "284 ms" }, every: { kind: CONSTANT, quantity: "7 ms" }
        do: [
          { kind: HOLD, role: EXCITATION, at: { kind: CONSTANT, quantity: "0 ms" }
            settings: [{ kind: COIL, part: "body" }]
            stated: [{ kind: FLIP_ANGLE, part: "body", value: { kind: CONSTANT, quantity: "9 deg" } }] }
          { kind: READ, part: "head", gives: ["kx"], at: { kind: CONSTANT, quantity: "3 ms" } }
        ] }
    ]
  }]
}
```

- **TE and TI are worked out.** `untilRead` of a hold says how long after it the middle of the
  frequencies was read. Here that is 3 ms for the excitation, which is TE, and 903 ms for the inversion:
  less the 3 ms, TI is 900 ms.
- **A header that only has TR, TE and a flip angle** does not say how the lines were gone through. Then the
  loop has a name and no axis, and the read makes all of them, at TE:

  ```graphql
  { kind: LOOP, name: "repetition", every: { kind: CONSTANT, quantity: "2 s" }                   # TR
    do: [
      { kind: HOLD, role: EXCITATION, at: { kind: CONSTANT, quantity: "0 ms" }, settings: [ … ] }
      { kind: READ, part: "head", gives: ["ky", "kx"], at: { kind: CONSTANT, quantity: "30 ms" } } # TE
    ] }
  ```

- **Which sequence it was** is played out in the blocks. What the scanner calls it is a `SEQUENCE`
  in the recording's `stated`. It may have several, told apart by `of`.
- **Where the usual numbers go:** acceleration, partial Fourier (`fraction`) and the encoding direction
  (`reversed`) are of the raw axis; the echo train length is its `size`, the echo spacing the `every` of
  its loop; how many slices were excited at once is the `MULTIBAND_FACTOR` its pulse states, and the slices
  then share their `starts`.
- **`at` is the middle** of a pulse or an echo, since that is what TE and TI are counted to. That comes with
  the coil and the gradients: a camera beside them began its exposure at its `at`.
- **Several pulses of one coil** are in turn, or say when each was. Two that are only said to have run
  together are refused: a coil has one flip angle at a time.
- **How long a pulse was** is rarely in a header. Leave its `duration` out.
- **A header that names no coil** still had one that transmitted and one that received: give them an id,
  such as `transmit` and `receive`, and nothing else.
- **A pulse no header states** is left out, even where it follows from the sequence's name.
- **The coil's elements** are combined before anybody sees them: `combined` on a `BLOCK` around the read,
  such as `ADAPTIVE`, says how.
- **The gradients** are the coils that make the field differ from place to place. Their part is called
  `GRADIENT`. A diffusion weighting is their `strength`, direction, `gradientDuration` and
  `gradientSeparation`; the b-value is what those came to.
- **The flip angle** is what was asked for, as the header has it, and not what the tissue got.
- **What the values are** -- a phase in rad, a velocity in cm/s, a CT's HU -- is the `meaning` of an
  anchor.
