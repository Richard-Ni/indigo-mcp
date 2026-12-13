*** Settings ***
Documentation     Every CCD_IMAGE_FORMAT the Gemini main camera offers writes a valid file.
...
...               Each test runs its own short sequence that selects the format and captures a
...               one second frame, then verifies the file that CCD_IMAGE_FILE reports:
...               extension, size and the structural signature that belongs to that format
...               (FITS cards, XISF XML header, RAW2 header, JPEG markers, TIFF IFD, DNG tags).
...               Camera settings are restored afterwards.
...
...               Requires NOVA_PAT in the environment and the SSH key that Nova registers
...               for the device. See ../README.md for the invocation.
Library           ../libs/IndigoDeviceLibrary.py    WITH NAME    Indigo
Suite Setup       Prepare Device
Test Teardown     Clean Up Capture Directory
Suite Teardown    Restore Device And Disconnect
Default Tags      hardware    gemini    formats

*** Variables ***
${DEVICE_ID}          CAM-6f52bed3cb4bcaec
${CAMERA}             EDS Camera
${IMAGER}             Imager Agent
${EXPOSURE_S}         1
${SEQUENCE_NAME}      RobotFormatProbe.json
${CAPTURE_DIR}        ${EMPTY}

*** Test Cases ***
Sequence Writes A Fits Frame
    [Documentation]    16 bit two dimensional FITS with the sensor geometry and a complete header.
    [Tags]    fits
    Capture Format And Verify    FITS    .fits    fits    Indigo.Assert Fits Image

Sequence Writes An Xisf Frame
    [Documentation]    XISF with a header block that declares the sensor geometry and UInt16 samples.
    [Tags]    xisf
    Capture Format And Verify    XISF    .xisf    xisf    Indigo.Assert Xisf Image

Sequence Writes An Indigo Raw Frame
    [Documentation]    RAW2 file: 12 byte INDIGO header, mono16 payload, optional metadata trailer.
    [Tags]    raw
    Capture Format And Verify    RAW    .raw    raw    Indigo.Assert Raw Image

Sequence Writes A Jpeg Frame
    [Documentation]    Complete JPEG stream with start and end markers; this is the encoder size,
    ...                not the full sensor geometry.
    [Tags]    jpeg
    Capture Format And Verify    JPEG    .jpeg    jpeg    Indigo.Assert Jpeg Image

Sequence Writes A Tiff Frame
    [Documentation]    16 bit LZW TIFF of the sensor geometry whose ifd0 carries an INDIGO description.
    [Tags]    tiff
    Capture Format And Verify    TIFF    .tiff    tiff    Indigo.Assert Tiff Image

Sequence Writes A Lossless Dng Frame
    [Documentation]    DNG raw with DNGVersion tags whose CFA SubIFD is lossless JPEG compressed.
    [Tags]    dng
    Capture Format And Verify    DNG_LOSSLESS    .dng    dng    Assert Dng Lossless Image

Sequence Writes An Uncompressed Dng Frame
    [Documentation]    DNG raw with DNGVersion tags whose CFA SubIFD is stored uncompressed.
    [Tags]    dng
    Capture Format And Verify    DNG_UNCOMPRESSED    .dng    dng    Assert Dng Uncompressed Image

*** Keywords ***
Prepare Device
    Indigo.Connect To Device
    Indigo.Assert Inactive Processes    ${IMAGER}
    Indigo.Assert Sequence Idle
    Indigo.Assert Property Switch    ${IMAGER}    FILTER_CCD_LIST    ${CAMERA}
    ${sensor}=    Indigo.Read Property Items    ${CAMERA}    CCD_INFO
    Set Suite Variable    ${SENSOR_WIDTH}    ${sensor}[WIDTH]
    Set Suite Variable    ${SENSOR_HEIGHT}    ${sensor}[HEIGHT]
    Indigo.Remember Capture Settings    ${CAMERA}    ${IMAGER}

Capture Format And Verify
    [Arguments]    ${format}    ${extension}    ${kind}    ${verifier}
    Indigo.Assert Inactive Processes    ${IMAGER}
    ${epoch}=    Get Time    epoch
    ${directory}=    Set Variable    /media/ssd/robot-fmt-${format.lower()}-${epoch}/
    Set Test Variable    ${CAPTURE_DIR}    ${directory}
    ${mode}=    Create Dictionary    DIR=${directory}    PREFIX=fmt_%2I    OBJECT=FormatProbe
    Indigo.Set Text Items    ${IMAGER}    CCD_LOCAL_MODE    ${mode}
    ${name}=    Set Variable    RobotFmt${format}
    ${document}=    Indigo.Build Sequence Document    ${name}
    ...    image_format=${format}    exposure_s=${EXPOSURE_S}    count=1    camera=${CAMERA}
    Indigo.Save Sequence File    ${SEQUENCE_NAME}    ${document}
    Indigo.Run Sequence File    ${SEQUENCE_NAME}
    ${state}=    Indigo.Wait For Sequence Completion    timeout=180    name=${name}
    Should Be Equal    ${state}[status]    succeeded    msg=${format} sequence failed: ${state}
    ${selected}=    Indigo.Read Property Items    ${CAMERA}    CCD_IMAGE_FORMAT
    Should Be Equal    ${selected}[${format}]    ${True}
    ...    msg=camera did not keep ${format} after the sequence
    ${file}=    Indigo.Read Property Items    ${CAMERA}    CCD_IMAGE_FILE
    ${path}=    Set Variable    ${file}[FILE]
    Should Contain    ${path}    ${directory}    msg=${format} image was not written to the run directory
    Should End With    ${path}    ${extension}    msg=${format} image does not use the ${extension} extension
    ${size}=    Indigo.Ssh File Size    ${path}
    Should Be True    ${size} > 10000    msg=${format} file is suspiciously small: ${size} bytes
    ${info}=    Indigo.Inspect Image File    ${path}    ${kind}
    Run Keyword    ${verifier}    ${info}    ${SENSOR_WIDTH}    ${SENSOR_HEIGHT}

Assert Dng Lossless Image
    [Arguments]    ${info}    ${width}    ${height}
    Indigo.Assert Dng Metadata    ${info}    expected_model=ArcBlue Imaging    compression=7

Assert Dng Uncompressed Image
    [Arguments]    ${info}    ${width}    ${height}
    Indigo.Assert Dng Metadata    ${info}    expected_model=ArcBlue Imaging    compression=1

Clean Up Capture Directory
    Run Keyword If    '${CAPTURE_DIR}' != ''    Indigo.Remove Remote Tree    ${CAPTURE_DIR}

Restore Device And Disconnect
    Run Keyword And Ignore Error    Indigo.Restore Capture Settings    ${CAMERA}    ${IMAGER}
    Indigo.Disconnect From Device
