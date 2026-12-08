# STM32F411 electronic load firmware

This firmware provides an initial constant-current control and USB CDC command
interface for the electronic-load PCB. It uses a layered C++20 superloop while
keeping STM32Cube-generated startup and HAL code in C.

## Implemented hardware

- DAC8552 setpoint output on SPI3: PC10/SCK, PC12/MOSI, PA15/SYNC.
- 1.625 V filtered current comparator reference PWM on PB10/TIM2_CH3.
- INA226 voltage/current/power monitor on I2C1 with direct VBUS sensing and PB5 alert shutdown.
- Fast analog current feedback on PA4 and multiplexed sense on PA5, selected by PC2/PC3.
- Load enable `TC_EN` on PA6. Gate-drive switches `SW_CHA`/`SW_CHB` on PB9/PD2.
- Feedback resets `RES_CHA`/`RES_CHB` on PB8/PB3. Low closes the reset path.
- Fan PWM on PC8/TIM3_CH3 and active-low status LED on PC13.
- Beeper PWM on PA9/TIM1_CH2 at 3 kHz. `BeeperEnabled` in `lib/app/app.hpp`
  controls the beeper at build time.
- USB FS CDC command transport.

## Output sequence

At boot and with input off, `TC_EN` and both driver switches are low, and
both feedback resets are held low. `INP ON` writes zero to both DAC channels,
then allows at least 1 ms for the DAC and reset network to settle. The firmware
closes the selected driver switches with the resets still asserted, releases
the selected resets, raises `TC_EN`, and starts the current ramp from zero.
Unselected channels stay disconnected and in reset. `INP?` reports the
commanded input state, including the startup settling time.

`INP OFF` and latched faults pull `TC_EN` low, open both driver switches,
assert both resets, and then clear both DAC outputs. The INA226 alert performs
the GPIO steps in its ISR. The fast-current ADC watchdog cuts the same pins at
6.50 A and retries after at least 1 ms with the last DAC setpoint if protection
checks pass. `DIAG:LIM?` reports this minimum off-time in microseconds.

USB suspend, CDC deinitialization or reconfiguration, and a falling DTR signal
from an open CDC terminal also disconnect the drivers and reset the feedback
loops in the interrupt callback. The main loop then runs the normal input-off
sequence to zero both DAC channels and drop commands from the retired session.
The saved current and existing fault latch remain available. After reconnecting,
read `INP?` to confirm OFF and send a new `INP ON` only to enable the load again.
The host application asserts DTR when it opens the port and deasserts it when
it closes the port. A CDC session that has used DTR accepts commands again once
DTR is asserted or the CDC class is configured afresh.

Firmware 0.3.9 also offers a watched output interval for automatic tests. Start
it with `INP:WDOG ON` while off and renew it with `INP:WDOG:KEEP` while the
test has fresh samples and a valid contract. The firmware disables and zeros
the load when 1,500 ms have passed since the start or last renewal. Late renewals
return `0` and cannot restart the output. Ordinary `INP ON` uses manual control.

Software protection defaults to 36 V, 6.50 A, 110 W, and 80 °C. The firmware
accepts thresholds of 0.01–36 V, 0.01–6.50 A, 0.01–110 W, and 30–80 °C
while input is off. The ADC clamp, INA226 alert, and analog comparator each act
at a nominal 6.50 A independently of the configurable software threshold. The
software power protection uses the INA226 power measurement. The
temperature field stays at its default when temperature protection is disabled.

The `.ioc` defines the PA4/PA5 continuous scan, DMA2 Stream0, and both IRQs.
`AnalogMonitor` starts the DMA transfer, masks half/full-transfer interrupts,
and controls the fast-current watchdog at runtime.

> **Temporary board configuration:** the analog multiplexer and thermistors are
> not populated, so temperature validity and over-temperature protection are
> disabled by `TemperatureProtectionEnabled` in `load_controller.hpp`. Restore
> it to `true` after installing and validating the temperature-sensing hardware.
> The INA240 fast-current monitor is populated and its protection remains
> enabled by `FastCurrentProtectionEnabled`.
> Both power channels are populated. The selected output mode can be A, B, or
> BOTH. `SOUR:CURR` always means total load current; BOTH mode divides that
> current equally between A and B so a mode change cannot double the total
> current. Mode changes are accepted only while the load is disabled.

## USB CDC commands

Commands are ASCII and terminated with CR or LF. Short and long forms are
accepted where shown.

Successful input state changes and current changes sound for 100 ms. Channel and
fan settings, fault clear, protection settings, and reset also have a short
confirmation. Queries and rejected commands are silent. A newly latched fault
preempts confirmation sounds and starts one 5 s alarm. A confirmation requested
during the alarm can play after it ends.

| Command | Description |
| --- | --- |
| `*IDN?` | Read device identification. |
| `*RST` | Disable the load and reset the requested current to zero. Protection thresholds persist across this command. |
| `SOUR:CURR <A>` / `SOURCE:CURRENT <A>` | Set requested total CC current up to 2.5 A in A or B mode or 6 A in BOTH mode. |
| `SOUR:CURR?` | Read requested current. |
| `SOUR:CHAN A|B|BOTH` | Select A, B, or both power loops while disabled. In single-channel mode, a higher saved setpoint is reduced to 2.5 A. |
| `SOUR:CHAN?` | Read the selected power-loop mode. |
| `FAN:DUTY <percent>` | Set manual fan PWM duty from 0–100%. Below 30% is rejected while enabled. The timed cooldown locks the duty. Full-speed fault cooling takes priority. |
| `FAN:DUTY AUTO` | Resume automatic fan control from measured input power. |
| `FAN:DUTY?` | Read the effective fan PWM duty. |
| `INP ON` / `INP OFF` | Enable or disable the load input. |
| `INP?` | Read input state. |
| `SYST:WDOG?` | Read watched input timeout in milliseconds and the expiry count since boot. |
| `INP:WDOG ON` | Start watched input. Replies `1` or `ERROR,<message>`. |
| `INP:WDOG:KEEP` | Renew watched input. Replies `1` while active or `0` after shutdown. |
| `MEAS:VOLT?`, `MEAS:CURR?`, `MEAS:POW?` | Read INA226 measurements. |
| `MEAS:TEMP?` | Read left and right heatsink temperatures. |
| `MEAS:ALL?` | Read voltage, current, power, and both temperatures. |
| `STAT?` | Read state, latched fault, and requested current. |
| `SYST:FAULT:CLEAR` | Clear a fault after the measured condition is safe. |
| `SYST:PROT?` | Read `V,A,W,degC,temperature_enabled`. The final field is 0 or 1. |
| `SYST:PROT <V>,<A>,<W>,<degC>` | Set all software protection thresholds together while the input is off. |
| `SYST:PROT:DEF` | Restore firmware defaults while the input is off. |
| `SYST:ERR?` | Pop the oldest command error. |
| `DIAG:DAC <A>` | Write a DAC setpoint in the selected channel mode while the power stage is disconnected. |
| `DIAG:DAC:ZERO` | Set both DAC channels to zero; while enabled, keep the load in manual DAC mode. |
| `DIAG:DAC:VOLT?` | Read the last successfully written channel 1 and 2 DAC voltages. |
| `DIAG:DAC:MODE?` | Read `AUTO` or `MANUAL` DAC control mode. |
| `DIAG:DAC:VOLT <channel>,<V>` | Set a DAC output directly. With input OFF: 0–2.5 V. With input ON: only the selected output channel(s), with A+B total no more than 0.9375 V (2.5 A equivalent). |
| `DIAG:MEAS?` | Read combined/INA226/fast-current/temperature validity, fast current, and sample age. |
| `DIAG:OC?` | Read the latched over-current source and the INA226/fast-current samples captured at the trip. |
| `DIAG:LIM?` | Read the watchdog threshold, minimum off-time in microseconds, and the limit event count. |
| `DIAG:INA?` | Read INA226 configuration, raw shunt, calibration, mask/status, and alert-limit registers. Reading it also clears a latched INA226 alert. |

The protection write and restore commands reply with the active settings in
the same format as `SYST:PROT?`, or with `ERROR,<message>` on rejection.
These commands leave latched faults in place. Thresholds are stored in RAM
and return to defaults when the MCU reboots.

Transient INA226/ADC read errors retain the last valid measurement. A sustained
measurement outage longer than 100 ms latches `MEASUREMENT_FAILURE`; DAC/SPI
write failures latch `OUTPUT_FAILURE`, while initialization failures retain the
`SENSOR_FAILURE` name.

For first power-up, use a current-limited bench supply and no high-power input.
Confirm PA6, PB9, PD2, PB8, and PB3 stay low, PA15 idles high, PB10 is
approximately 49.3% duty, and both DAC channels remain at zero. Then verify
measurements before trying a small setpoint such as `SOUR:CURR 0.05` followed by
`INP ON`. Check the selected channel's `SW_CHx`, `RES_CHx`, and gate voltage on
the scope during enable and disable. The firmware's commanded DAC conversion is
0.375 V/A per channel (0.13125 V at 0.35 A in single-channel mode).

For a DAC communication check with the power stage disabled, select `SOUR:CHAN BOTH`
and send `DIAG:DAC 1`. Both DAC outputs should measure approximately 0.1875 V.
Send `DIAG:DAC:ZERO` and confirm that both outputs return to approximately 0 V.

`DIAG:DAC:VOLT?` reports the commanded DAC values tracked by the firmware. The
DAC8552 has no output readback ADC, so these values are not physical voltage
measurements. A live single-channel write first zeroes both outputs, then enters
manual DAC mode. Subsequent writes persist until `SOUR:CURR` resumes automatic
control from zero, or `INP OFF` disables and zeroes the load. The existing
INA226/ADC current protection and fault shutdown remain active in manual mode.

The fan stays off at power-up. When the load is enabled, automatic duty starts
at 10% and increases linearly with measured INA226 input power, reaching 100%
at 30 W. Disabling an active load holds the effective duty for 10 seconds,
then stops the fan. Enabling the load again resumes active fan control
immediately. Power above 30 W while enabled or a latched fault forces 100% in
either mode. After cooldown, an explicit manual command can run the fan with
the load off. A manual duty below 30% rises to 30% when the load is enabled.
Use `FAN:DUTY AUTO` to resume automatic control after a manual set.

In BOTH mode, automatic constant-current control inverts a continuous
piecewise-linear fit before sharing the DAC setpoint equally between channels.
The fit uses 27 external-ammeter readings at original settings from 0.2 to
5.4 A. It passes through zero and changes slope at the original 3.2 A
setting, corresponding to a 3.5147 A calibrated target. Targets above the
model's fitted endpoint of 5.9189 A extrapolate the upper segment. The highest
external-ammeter reading in the sweep was 5.943 A.
