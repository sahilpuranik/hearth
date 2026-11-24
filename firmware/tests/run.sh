#!/bin/bash
# Build + run host tests for firmware logic. Optional arg: CSV (ms,raw) to replay.
ARG=""; [ -n "$1" ] && ARG="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
cd "$(dirname "$0")" && c++ -std=c++17 -O1 -Wall -o /tmp/hearth_pad_test pad_detector_test.cpp && /tmp/hearth_pad_test $ARG
