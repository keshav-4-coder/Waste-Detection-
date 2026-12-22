/*
  Smart Dustbin - Arduino firmware (v2)

  Wiring (servos use their OWN 5-6 V supply; join its minus to an Arduino GND):
    Rotating servo signal -> pin 6        Tilt (throwing) servo signal -> pin 5
    Optional fill-level sensors (HC-SR04): organic TRIG 7 / ECHO 8, inorganic TRIG 11 / ECHO 12

  Serial protocol, 9600 baud, one letter per command (main.py sends O or I):
    O / I     sort organic / inorganic   -> "ORGANIC"/"INORGANIC", then "LEVEL ..." and "DONE"
    X         emergency stop: return the tray to rest -> "STOPPED"
    L         report the bin levels      -> "LEVEL <organic %> <inorganic %>"  (-1 = no sensor)
    P         ping                       -> "PONG"
    r<angle>  test the rotating servo, e.g. r45
    t<angle>  test the tilt servo, e.g. t120
*/
#include <Servo.h>

// ---------------- settings ----------------
const int ROTATE_PIN = 6;
const int TILT_PIN = 5;

const int ROT_REST = 90, ROT_ORGANIC = 0, ROT_INORGANIC = 180;
const int TILT_FLAT = 90, TILT_DROP = 120;   // if the tray tips the wrong way use 60

const bool USE_LEVEL_SENSORS = false;        // set true after fitting two HC-SR04 sensors
const int TRIG_ORG = 7, ECHO_ORG = 8;
const int TRIG_INO = 11, ECHO_INO = 12;
const int BIN_DEPTH_CM = 30;                 // distance from the sensor to the bottom of an empty bin

// ---------------- state ----------------
Servo rotor, tilt;
int rotPos = ROT_REST, tiltPos = TILT_FLAT;
bool aborted = false;

// An X in the serial buffer stops the current movement.
bool stopRequested() {
  if (Serial.available() && Serial.peek() == 'X') {
    Serial.read();
    aborted = true;
  }
  return aborted;
}

// Move slowly to the target angle, taking about ms milliseconds. Returns false if stopped.
bool moveOver(Servo &s, int &pos, int target, unsigned long ms) {
  int start = pos;
  int steps = abs(target - start);
  if (steps == 0) return true;
  int dir = (target > start) ? 1 : -1;
  unsigned long pause = ms / steps;
  for (int i = 1; i <= steps; i++) {
    if (stopRequested()) return false;
    s.write(start + dir * i);
    pos = start + dir * i;
    delay(pause);
  }
  return true;
}

bool pauseFor(unsigned long ms) {
  unsigned long end = millis() + ms;
  while (millis() < end) {
    if (stopRequested()) return false;
    delay(10);
  }
  return true;
}

void goHome() {            // fast return to the rest position
  tilt.write(TILT_FLAT);   tiltPos = TILT_FLAT;
  delay(300);
  rotor.write(ROT_REST);   rotPos = ROT_REST;
}

// ---------------- fill level ----------------
int levelPercent(int trigPin, int echoPin) {
  digitalWrite(trigPin, LOW);  delayMicroseconds(3);
  digitalWrite(trigPin, HIGH); delayMicroseconds(10);
  digitalWrite(trigPin, LOW);
  long us = pulseIn(echoPin, HIGH, 30000UL);   // time out after 30 ms
  if (us == 0) return -1;                      // no echo: sensor missing
  int cm = (int)(us / 58);
  return constrain(100L * (BIN_DEPTH_CM - cm) / BIN_DEPTH_CM, 0, 100);
}

void printLevels() {
  int o = -1, i = -1;
  if (USE_LEVEL_SENSORS) {
    o = levelPercent(TRIG_ORG, ECHO_ORG);
    i = levelPercent(TRIG_INO, ECHO_INO);
  }
  Serial.print("LEVEL ");
  Serial.print(o);
  Serial.print(" ");
  Serial.println(i);
}

// ---------------- sorting ----------------
// rotate to the side, tilt to throw, come back to rest
bool sortWaste(int side) {
  if (!moveOver(rotor, rotPos, side, 4000)) return false;
  if (!pauseFor(1000)) return false;
  if (!moveOver(tilt, tiltPos, TILT_DROP, 2000)) return false;
  if (!pauseFor(1000)) return false;
  if (!moveOver(tilt, tiltPos, TILT_FLAT, 2000)) return false;
  if (!moveOver(rotor, rotPos, ROT_REST, 4000)) return false;
  return true;
}

void setup() {
  Serial.begin(9600);
  Serial.setTimeout(100);
  pinMode(LED_BUILTIN, OUTPUT);
  if (USE_LEVEL_SENSORS) {
    pinMode(TRIG_ORG, OUTPUT);  pinMode(ECHO_ORG, INPUT);
    pinMode(TRIG_INO, OUTPUT);  pinMode(ECHO_INO, INPUT);
  }
  rotor.attach(ROTATE_PIN);
  tilt.attach(TILT_PIN);
  rotor.write(ROT_REST);
  tilt.write(TILT_FLAT);
  Serial.println("Ready");
}

void loop() {
  if (!Serial.available()) return;
  char c = Serial.read();

  if (c == 'O' || c == 'I') {                    // sent by main.py
    Serial.println(c == 'O' ? "ORGANIC" : "INORGANIC");
    aborted = false;
    digitalWrite(LED_BUILTIN, HIGH);
    bool ok = sortWaste(c == 'O' ? ROT_ORGANIC : ROT_INORGANIC);
    if (!ok) {
      goHome();
      Serial.println("STOPPED");
    }
    digitalWrite(LED_BUILTIN, LOW);
    while (Serial.available()) Serial.read();    // ignore anything sent meanwhile
    printLevels();
    Serial.println("DONE");                      // tells main.py it can continue
  } else if (c == 'X') {
    goHome();
    Serial.println("STOPPED");
  } else if (c == 'L') {
    printLevels();
  } else if (c == 'P') {
    Serial.println("PONG");
  } else if (c == 'r' || c == 't') {             // manual test, e.g. r45 or t120
    int angle = Serial.parseInt();
    if (angle >= 0 && angle <= 180) {
      aborted = false;
      if (c == 'r') moveOver(rotor, rotPos, angle, 1000);
      else moveOver(tilt, tiltPos, angle, 1000);
      Serial.println(angle);
    }
  }
}
