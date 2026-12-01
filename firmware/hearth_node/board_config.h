// board_config.h — THE ONLY FILE that knows which board/pins we use.
// Porting ESP32 -> Arduino Nano 33 IoT should only touch this file
// (plus the small #if blocks in hw_*.h that wrap board-specific APIs).
//
// Enable a part by setting its NUM_/HAS_ flag once it is wired and tested.
// Unwired analog pins float and produce garbage events, so NUM_PADS must
// equal the number of pads that are actually wired (with their 1k pulldown).
#pragma once

#define FW_VERSION 1

// ---------------- how many parts are wired right now ----------------
#ifndef NUM_PADS
#define NUM_PADS 3        // pads wired, seat 0..NUM_PADS-1
#endif
#ifndef HAS_SERVO
#define HAS_SERVO 1
#endif
#ifndef HAS_LEDS
#define HAS_LEDS 1
#endif
#ifndef NUM_VIBES
#define NUM_VIBES 0
#endif
#ifndef HAS_MIC
#define HAS_MIC 1
#endif
#ifndef NUM_BUTTONS
#define NUM_BUTTONS 0
#endif

#define SERVO_MIN_DEG 20   // S commands are clamped here, clear of the end stops
#define SERVO_MAX_DEG 250
#define LED_COUNT 12
#define LED_MAX_BRIGHTNESS 70   // of 255; keeps 12 LEDs < ~250 mA on the power bank
#define VIBE_DUTY 160           // of 255; coin motors are 3V parts on a 5V supply

#if defined(ARDUINO_ARCH_ESP32)
// ===== Freenove ESP32-WROVER (dev stand-in) =====
// Assumes the CAMERA MODULE IS UNPLUGGED, which frees GPIO 4,5,18-27,34-39.
// ADC2 pins (13,14,25-27) are fine because we never start WiFi.
#define BOARD_NAME "esp32wrover"
#define ADC_BITS 12
static const int PAD_PINS[4]    = {32, 33, 14, 15};   // camera left installed: 34/35 are camera pins; 14/15 are ADC2 (no WiFi, fine)
static const int VIBE_PINS[4]   = {18, 19, 21, 4};    // -> NPN base via 1k
static const int BUTTON_PINS[2] = {2, 0};            // to GND, internal pull-up (13 reserved for servo, 14 is pad 3)
#define SERVO_PIN 13   // 23 is a camera pin (camera left installed)
#define LED_PIN   22                                  // -> 74AHCT125 -> ring DIN
#define MIC_SCK   26
#define MIC_WS    25
#define MIC_SD    27

#elif defined(ARDUINO_SAMD_NANO_33_IOT)
// ===== Arduino Nano 33 IoT (final demo board) — VERIFY ON ARRIVAL =====
// I2S is fixed by the core: SD=D4, SCK=A3, FS=A2 (variants/nano_33_iot/variant.h)
// so pads cannot use A2/A3.
#define BOARD_NAME "nano33iot"
#define ADC_BITS 12
static const int PAD_PINS[4]    = {A6, A7, A0, A1};   // 12/1 table: Ana = yellow/white A6, Ben = green/orange A7, Cy = red/blue A0. Not A2/A3 (mic I2S) or A4/A5 (onboard I2C pull-ups)
static const int VIBE_PINS[4]   = {2, 3, 5, 10};      // PWM-capable
static const int BUTTON_PINS[2] = {7, 8};
#define SERVO_PIN 9
#define LED_PIN   6
#define MIC_SCK   A3   // fixed by core, listed for documentation
#define MIC_WS    A2
#define MIC_SD    4

#else
#error "Unknown board: add a pin block to board_config.h"
#endif
