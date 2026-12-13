# Acceptance test cases

Robot Framework suites that drive a real device over its INDIGO server and verify
the on‑device artefacts through SSH. They are separate from `tests/`, which holds
the offline pytest suite for the MCP server.

```
test/cases/
├── README.md
├── libs/
│   ├── IndigoDeviceLibrary.py   # Robot keywords: Nova endpoints, INDIGO, SSH, assertions
│   ├── tiff_dng.py              # TIFF/DNG structure inspector (sparse byte windows)
│   └── image_files.py           # FITS, XISF, RAW and JPEG signature inspectors
└── gemini/
    ├── dng_sequence_exposure.robot
    └── image_formats.robot
```

## Requirements

- `NOVA_PAT` in the environment (Nova admin API token). The library never prints it.
- The SSH key Nova registers for the device: `~/.ssh/id_ed25519_edsadmin`.
- The device must be idle: no running sequence, no active Imager Agent process.
- `robotframework` and `requests`; `indigo_mcp` is imported from `src/`.

## Running

```bash
cd /home/nilicheng/code/indigo-mcp
PYTHONPATH=src uv run --no-project \
  --with robotframework --with requests --python 3.12 \
  robot --outputdir test/cases/reports test/cases/gemini/
```

Run a single suite by naming its file, or filter with tags such as
`--include dng`, `--include fits` or `--include smoke`.

Select by tag, e.g. `--include smoke` or `--exclude hardware` for a dry listing:

```bash
PYTHONPATH=src uv run --no-project --with robotframework --with requests --python 3.12 \
  robot --dryrun test/cases/gemini/dng_sequence_exposure.robot
```

## Suites

### `gemini/image_formats.robot`

One test per `CCD_IMAGE_FORMAT` option the main camera publishes (`FITS`, `XISF`,
`RAW`, `JPEG`, `TIFF`, `DNG_LOSSLESS`, `DNG_UNCOMPRESSED`). Each test runs its own
sequence with a one second capture and then checks the reported file:

| Format | Expected artefact |
| --- | --- |
| `FITS` | `SIMPLE = T`, `BITPIX 16`, `NAXIS 2`, `NAXIS1/2` equal to `CCD_INFO`, size a multiple of the 2880 byte record |
| `XISF` | `XISF0100` signature, an `Image` element with `geometry` equal to `CCD_INFO` and `sampleFormat='UInt16'` |
| `RAW` | `RAW2` signature (16 bit mono), 12 byte header whose width and height match `CCD_INFO`, payload not truncated |
| `JPEG` | start-of-image and end-of-image markers plus a frame header geometry (the encoder writes the preview size, not the full sensor) |
| `TIFF` | no DNG tags, `ImageWidth/ImageLength` equal to `CCD_INFO`, `BitsPerSample 16`, `Compression 5` (LZW), `Software` mentioning INDIGO |
| `DNG_LOSSLESS` | `DNGVersion`, `UniqueCameraModel`, CFA SubIFD (`PhotometricInterpretation 32803`) with `Compression 7` |
| `DNG_UNCOMPRESSED` | the same DNG tags with an uncompressed raw SubIFD (`Compression 1`) |

Known geometry details the assertions account for: the TIFF writer puts its IFD
after the pixel data, so the inspector reads both head and tail windows; the RAW
file appends a short metadata trailer after the payload; the DNG raw SubIFD is
padded to 8352 columns.

### `gemini/dng_sequence_exposure.robot`

### `gemini/dng_sequence_exposure.robot`

Stores a sequence that selects `DNG_LOSSLESS` and captures one 1 s frame, runs it
through the Scripting Agent, then verifies the artefact:

- the sequence finishes with `succeeded` and the run log records a completed
  `capture_batch` step plus a completed `select_image_format` step;
- `CCD_IMAGE_FILE` points into the directory the test chose and ends in `.dng`;
- the file is larger than 1 MB and is a little‑endian TIFF whose IFD0 carries
  `DNGVersion`/`UniqueCameraModel`, with a CFA (`PhotometricInterpretation 32803`)
  raw SubIFD compressed as lossless JPEG (`Compression 7`) and at least as wide as
  `CCD_INFO`.

The camera format, upload mode and `CCD_LOCAL_MODE` values are snapshotted before
the run and restored in the suite teardown; the temporary capture directory is
removed in the test teardown.

## Conventions for new suites

- One behaviour per suite; put reusable device access in `libs/`.
- Never assert on timestamps printed by the operator; read state back from INDIGO
  or from the filesystem.
- Snapshot and restore every setting a suite changes, in the teardown, even when
  the test fails.
- Keep `tests/` (pytest, no hardware) green — these suites are the hardware layer.
