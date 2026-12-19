# The room estimate

There is no sensor in the room. Everything the product says about indoor temperature is an
estimate built from the outdoor forecast and a description of the house, and every screen
that shows it says **estimated, not measured**.

## Model

```
room_low = outdoor_min
         + 5.0    thermal base (an occupied room holds heat above the outdoor low)
         + floor  (ground +1.0, first +0.4, second 0.0, third -0.4, above -0.8)
         + insulation (good +1.5, average 0.0, poor -1.2)
         + heater (5.0 if the heater is on overnight, else 0)
clamped to [outdoor_min + 2.0, outdoor_min + 10.0]
```

`outdoor_min` is the minimum hourly temperature between 20:00 tonight and 08:00 tomorrow in
the parent's city, from the Open-Meteo forecast.

## Worked example

Shimla, 19 December: outdoor minimum 3.8 °C, second floor, no heater, poor insulation.

```
3.8 + 5.0 + 0.0 + (-1.2) + 0.0 = 7.6 °C
```

Below the 18 °C minimum, so the sentence names an action: switch the heater on before bed.

## What this is not

- It is not a measurement, and it is not calibrated against a real room.
- It does not model wind chill, window state, roof insulation, occupancy, or the difference
  between a bedroom and the rest of the house.
- The offsets are engineering judgement, chosen to be conservative and explainable, not
  regression coefficients. A real deployment would replace them with a single cheap sensor
  per house and a calibration step.

## Why ship an estimate at all

Because the alternative for most families is nothing. A parent will not install a sensor and
will not read a dashboard. An estimate that says "about 8 °C in her room tonight, below the
18 °C minimum" is enough to make the child call, and the screen never pretends it is more
than that.
