#include <OneWireNg_CurrentPlatform.h>
#include <drivers/DSTherm.h>
#include <utils/Placeholder.h>

#define DS18B20_PIN 2
#define WATER_PIN   A0

static Placeholder<OneWireNg_CurrentPlatform> ow;

void setup() {
  Serial.begin(9600);
  while (!Serial);

  new (&ow) OneWireNg_CurrentPlatform(DS18B20_PIN, false);
  Serial.println("OneWireNg & Water Sensor Ready");
}

void loop() {
  DSTherm drv(ow);

  // 1. Tell the DS18B20 to measure temperature (~750 ms wait)
  drv.convertTempAll(DSTherm::MAX_CONV_TIME, false);

  // 2. Read the 9-byte scratchpad, retrying up to 3 times on CRC glitches
  Placeholder<DSTherm::Scratchpad> scrpd;
  OneWireNg::ErrorCode ec;

  for (int attempt = 0; attempt < 3; attempt++) {
    ec = drv.readScratchpadSingle(scrpd);
    if (ec == OneWireNg::EC_SUCCESS) break;
    delay(10);
  }

  // 3. Print temperature if CRC passed
  if (ec == OneWireNg::EC_SUCCESS) {
    long temp = scrpd->getTemp(); // Returns temp in 1/1000 °C
    float tempC = temp / 1000.0;
    float tempF = (tempC * 1.8) + 32.0;

    Serial.print("Temp: ");
    Serial.print(tempC);
    Serial.print(" °C / ");
    Serial.print(tempF);
    Serial.print(" °F");
  } else {
    Serial.print("Temp: Read Error (Code ");
    Serial.print(ec);
    Serial.print(")");
  }

  // 4. Read Water Sensor
  int waterLevel = analogRead(WATER_PIN);
  Serial.print("  |  Water: ");
  Serial.println(waterLevel);

  delay(1000);
}
