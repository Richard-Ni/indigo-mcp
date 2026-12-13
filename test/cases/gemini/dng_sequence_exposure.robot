*** Settings ***
Documentation     Gemini main camera writes a DNG file from a Sequencer exposure.
...
...               The suite stores a sequence that selects DNG_LOSSLESS and captures one
...               one second frame, runs it through the Scripting Agent, then verifies on the
...               device filesystem that the produced file is a real DNG raw image and not a
...               renamed FITS or TIFF. The capture format, upload mode and local output
...               settings of the camera are restored afterwards.
...
...               Requires NOVA_PAT in the environment and the SSH key that Nova registers
...               for the device. See ../README.md for the invocation.
Library           ../libs/IndigoDeviceLibrary.py    WITH NAME    Indigo
Test Setup        Prepare Device
Test Teardown     Clean Up Capture Directory
Suite Teardown    Restore Device And Disconnect
Default Tags      hardware    gemini    dng    sequence

*** Variables ***
${DEVICE_ID}          CAM-6f52bed3cb4bcaec
${CAMERA}             EDS Camera
${IMAGER}             Imager Agent
${IMAGE_FORMAT}       DNG_LOSSLESS
${EXPOSURE_S}         1
${SEQUENCE_NAME}      RobotDngProbe.json
${OUTPUT_DIR}         ${EMPTY}

*** Test Cases ***
Sequence Exposure Produces A DNG File
    [Documentation]    A 1 s Sequencer capture with DNG_LOSSLESS must leave a lossless CFA DNG raw
    ...                file on the device SSD, and the run log must attribute the frame to this run.
    [Tags]    smoke
    Verify Format Selection Is Dng
    Verify Dng Raw Structure
    Verify Run Log Attribution

*** Keywords ***
Prepare Device
    Indigo.Connect To Device
    Indigo.Assert Inactive Processes    ${IMAGER}
    Indigo.Assert Sequence Idle
    Indigo.Assert Property Switch    ${IMAGER}    FILTER_CCD_LIST    ${CAMERA}
    ${exposure}=    Indigo.Read Property Items    ${CAMERA}    CCD_EXPOSURE
    Should Be Equal As Numbers    ${exposure}[EXPOSURE]    0    msg=camera is exposing
    ${sensor}=    Indigo.Read Property Items    ${CAMERA}    CCD_INFO
    Set Test Variable    ${SENSOR_WIDTH}    ${sensor}[WIDTH]
    Set Test Variable    ${SENSOR_HEIGHT}    ${sensor}[HEIGHT]
    Indigo.Remember Capture Settings    ${CAMERA}    ${IMAGER}
    ${epoch}=    Get Time    epoch
    Set Test Variable    ${OUTPUT_DIR}    /media/ssd/robot-dng-${epoch}/
    ${mode}=    Create Dictionary    DIR=${OUTPUT_DIR}    PREFIX=robotdng_%2I    OBJECT=RobotDngProbe
    Indigo.Set Text Items    ${IMAGER}    CCD_LOCAL_MODE    ${mode}
    ${local}=    Indigo.Read Property Items    ${IMAGER}    CCD_LOCAL_MODE
    Should Be Equal    ${local}[DIR]    ${OUTPUT_DIR}
    ${document}=    Indigo.Build Sequence Document    RobotDngProbe
    ...    image_format=${IMAGE_FORMAT}    exposure_s=${EXPOSURE_S}    count=1    camera=${CAMERA}
    Indigo.Save Sequence File    ${SEQUENCE_NAME}    ${document}
    Indigo.Run Sequence File    ${SEQUENCE_NAME}
    ${state}=    Indigo.Wait For Sequence Completion    timeout=180    name=RobotDngProbe
    Should Be Equal    ${state}[status]    succeeded    msg=sequence failed: ${state}
    ${file}=    Indigo.Read Property Items    ${CAMERA}    CCD_IMAGE_FILE
    Set Test Variable    ${IMAGE_FILE}    ${file}[FILE]
    Should Contain    ${IMAGE_FILE}    ${OUTPUT_DIR}    msg=image was not written to the sequence directory
    Should End With    ${IMAGE_FILE}    .dng    msg=image file is not saved with a .dng extension
    ${size}=    Indigo.Ssh File Size    ${IMAGE_FILE}
    Should Be True    ${size} > 1000000    msg=DNG file is suspiciously small: ${size} bytes
    Set Test Variable    ${IMAGE_SIZE}    ${size}

Verify Format Selection Is Dng
    [Documentation]    The sequence itself must hold the camera on DNG_LOSSLESS.
    ${selected}=    Indigo.Read Property Items    ${CAMERA}    CCD_IMAGE_FORMAT
    Should Be Equal    ${selected}[${IMAGE_FORMAT}]    ${True}
    ...    msg=the camera did not keep DNG_LOSSLESS after the sequence finished

Verify Dng Raw Structure
    [Documentation]    The saved file must be a little endian TIFF carrying DNG tags and a CFA raw SubIFD.
    ${info}=    Indigo.Inspect Dng File    ${IMAGE_FILE}
    Indigo.Assert Dng Metadata    ${info}    expected_model=ArcBlue Imaging
    ${raw}=    Set Variable    ${info}[subifds][0]
    Should Be Equal As Integers    ${raw}[PhotometricInterpretation]    32803
    ...    msg=raw SubIFD is not CFA data
    Should Be Equal As Integers    ${raw}[Compression]    7
    ...    msg=raw SubIFD is not lossless JPEG compressed
    Should Be True    ${raw}[ImageWidth] >= ${SENSOR_WIDTH}
    ...    msg=DNG raw width ${raw}[ImageWidth] is narrower than the sensor ${SENSOR_WIDTH}
    Should Be True    ${raw}[ImageLength] >= ${SENSOR_HEIGHT}
    ...    msg=DNG raw height ${raw}[ImageLength] is narrower than the sensor ${SENSOR_HEIGHT}

Verify Run Log Attribution
    [Documentation]    The run log must show the format step and a completed capture step.
    ${events}=    Indigo.Sequence Log Events    20
    Indigo.Assert Capture Step Succeeded    ${events}
    ${formats}=    Evaluate    [e for e in $events if e.get('type') == 'select_image_format' and e.get('event') == 'step_succeeded']
    Should Not Be Empty    ${formats}    msg=no completed select_image_format step in the run log

Clean Up Capture Directory
    Run Keyword And Ignore Error    Indigo.Remove Remote Tree    ${OUTPUT_DIR}

Restore Device And Disconnect
    Run Keyword And Ignore Error    Indigo.Restore Capture Settings    ${CAMERA}    ${IMAGER}
    Indigo.Disconnect From Device
