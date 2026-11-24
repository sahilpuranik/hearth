#!/bin/bash
# Compile + upload + open the serial monitor (interactive; Ctrl-C to quit).
#   ./run.sh                          # firmware/hearth_node on the ESP32
#   ./run.sh firmware/padtest
#   BOARD=nano PORT=/dev/cu.usbmodem1101 ./run.sh
# If upload hangs at "Connecting...", hold the ESP32's BOOT button.
# Agents: don't use this (the monitor never exits). Use arduino-cli compile/upload,
# then tools/capture.py.
SKETCH=${1:-firmware/hearth_node}
case "${BOARD:-esp32}" in
  esp32) FQBN=esp32:esp32:esp32wrover; PORT=${PORT:-/dev/cu.wchusbserial210} ;;
  nano)  FQBN=arduino:samd:nano_33_iot; PORT=${PORT:?set PORT for the Nano} ;;
esac
arduino-cli compile --fqbn $FQBN "$SKETCH" && \
arduino-cli upload -p $PORT --fqbn $FQBN "$SKETCH" && \
arduino-cli monitor -p $PORT -c baudrate=115200
