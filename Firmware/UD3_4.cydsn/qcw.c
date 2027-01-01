/* ========================================
 * QCW ramp player, see qcw.h
 * ========================================
*/
#include <device.h>
#include "UD3config.h"
#include "UART1.h"
#include "ZCDtoPWM.h"
#include "interrupter.h"
#include "charging.h"
#include "console.h"
#include "analogs.h"
#include "qcw.h"

volatile qcw_struct qcw = {.state = QCW_IDLE, .halt_reason = HALT_NONE, .rep = 10};

static uint8  ramp_tbl[2][QCW_MAX_POINTS];
static volatile uint8  active_tbl;      //which table is being played, the other one is for loading
static volatile uint16 pending_points;  //nonzero = loaded table is to be swapped in at the next pulse
static volatile uint32 ticks;
static volatile uint32 link_tick;       //when we last heard from the other end
static volatile uint32 period_ticks = 10000;
static volatile uint32 period_count;
static volatile uint16 point;
static volatile uint8  limiter_flag;

static uint16 log_amps[2][QCW_MAX_POINTS];
static uint8  log_drive[2][QCW_MAX_POINTS];
static volatile uint8  log_tbl;         //the one that can be read, the other one is being written
static volatile uint8  log_held;
static uint32 log_total;
static uint32 log_drive_total;
static uint16 log_n;                    //ticks since the bridge came on, including the start

static uint32 log_scale;                //0.1A per count, x65536

/* The start of a pulse, before the ramp, when start_current is not 0 */
#define START_FIT_FROM      5           //ticks: the current has settled at half of start_current
#define START_RISE_FROM     8           //ticks: now it goes up
#define START_SPREAD        0.004f      //variance of the current over its square
#define START_CONFIRM       2           //ticks that the drive has to be up
#define START_MIN_AMPS      20          //0.1A, no conclusions below this
static uint16 start_n;                  //ticks
static uint16 start_fit_to;             //ticks
static uint8  start_hits;

/* Lowest frequency, see freq_check() */
#define FREQ_TICKS          3           //ticks in a row that have to be too slow
#define FREQ_CLKS           320000u     //PWM clocks in half a period, times the frequency in Hz*100: CPU_CLK_FREQ/200
static uint16 freq_half[FREQ_TICKS];    //half periods of the last ticks, PWM clocks
static uint8  freq_n;
static uint16 freq_longest;

static float  fit_n;                    //sums for the line, current in 0.1A and drive in counts of bus_filt
static float  fit_i;
static float  fit_v;
static float  fit_ii;
static float  fit_iv;
static float  fit_slope;
static float  fit_offset;

static void kick_watchdog(void)
{
    watchdog_reset_Control = 1;
    watchdog_reset_Control = 0;
}

static void outputs_off(void)
{
    current_limit_stop();
    QCW_enable_Control = 0;
    ramp.hold = 0;
    ramp.hold_drive = 0;
    ramp.modulation_value = 0;
    ramp.modulation_value_previous = 0;     //so that the next pulse is seen as a new one by ramp_control()
}

static uint8 fault_present(void)
{
    return ((UVLO_status_Status == 0) || (bus_command == BUS_COMMAND_FAULT));
}

//works out the drive for this point and keeps track of whether the bus could deliver it
static void play_point(void)
{
    ramp.modulation_value = ramp_tbl[active_tbl][point];
    ramp_control();
    qcw.bus_end = BUS_FILT_TO_DECIVOLTS(bus_filt);
    if(ramp.saturated && (qcw.sat_point == 0)) qcw.sat_point = point + 1;
}

static uint32 volts_to_filt(uint32 volts)
{
    return volts*BUS_FILT_NUM/BUS_FILT_DEN;
}

//Average current (0.1A) and drive (counts of bus_filt) of the 100uS that just ended, also into the recording
static void log_point(uint16 *amps, int32 *drive)
{
    uint32 total = current.total;
    uint32 n = (total - log_total)>>24;
    uint32 sum = (total - log_total) & 0xFFFFFF;
    uint32 v = 0;
    int32 d = 0;
    if(n) v = ((sum/n)*log_scale)>>16;
    log_total = total;
    *amps = (uint16)v;

    total = current.drive_total;
    n = (total - log_drive_total)>>24;
    sum = (total - log_drive_total) & 0xFFFFFF;
    log_drive_total = total;
    if(n) d = (((int32)(sum/n) - DRIVE_OFFSET)*(int32)bus_filt)/32768;
    *drive = d;

    if(log_n >= QCW_MAX_POINTS) return;
    log_amps[log_tbl^1][log_n] = (uint16)v;
    v = (d < 0) ? 0 : (uint32)d*255u/volts_to_filt(config.ramp_vmax);
    log_drive[log_tbl^1][log_n] = (v > 255) ? 255 : (uint8)v;
    log_n++;
}

static void log_finish(uint16 points)
{
    qcw.i_peak = (uint16)((((uint32)current.peak/LIM_SUM)*log_scale)>>16);
    if(log_held) return;
    log_tbl ^= 1;
    qcw.log_points = points;
    qcw.log_pulse = qcw.pulse_count;
}

void qcw_log_hold(uint8 hold)
{
    log_held = hold;
}

void qcw_log_get(uint16 i, uint16 *amps, uint8 *drive)
{
    *amps = log_amps[log_tbl][i];
    *drive = log_drive[log_tbl][i];
}

static void end_pulse(void)
{
    log_finish(log_n);
    outputs_off();
    qcw.state = QCW_WAIT;
    if(!qcw.continuous)
    {
        if(qcw.pulses_left) qcw.pulses_left--;
        if(qcw.pulses_left == 0) qcw_halt(HALT_DONE);
    }
}

/* ---- start of a pulse ----

With start_current set, a pulse does not begin with the ramp. The current limit first works at half of start_current,
then goes up to start_current in start_rise. The drive has its own ceiling that goes up to start_drive volts in the
same time, so a badly tuned current limit can not do much.

Without a spark the coil is a fixed load: the drive it takes is a straight line against the current. That line is
measured in the first part, where the voltage is too low for a spark, and does not need to be known beforehand. When a
spark forms it takes power out of the secondary, and the drive ends up above the line. More than start_detect volts and
the ramp starts, from its first point. If nothing happens within start_timeout, start_miss decides. */

static void start_drive_set(void)
{
    uint32 part = 0;                //of the way from half of start_current to all of it, x256
    uint32 end = START_RISE_FROM + (uint32)config.start_rise;
    if(start_n >= end) part = 256;
    else if(start_n > START_RISE_FROM) part = (256u*(start_n - START_RISE_FROM))/config.start_rise;
    current_limit_select(128u + part/2u);
    ramp.modulation_value = 1;      //anything but 0, which would be off
    ramp.hold_drive = volts_to_filt(config.start_drive);
    ramp.hold_part = (start_n < end) ? (256u*start_n)/end : 256u;
    ramp_control();
    qcw.bus_end = BUS_FILT_TO_DECIVOLTS(bus_filt);
}

static void start_begin(void)
{
    start_n = 0;
    start_hits = 0;
    start_fit_to = START_RISE_FROM + (2u*config.start_rise)/5u;
    fit_n = 0;
    fit_i = 0;
    fit_v = 0;
    fit_ii = 0;
    fit_iv = 0;
    start_drive_set();
}

//start_n ticks have passed, the last one with this current and drive. Returns 1 when a spark has formed
static uint8 start_check(uint16 amps, int32 drive)
{
    float i = (float)amps;
    float v = (float)drive;
    float d;

    if((start_n <= START_FIT_FROM)||(amps < START_MIN_AMPS)) return 0;
    //The line needs currents that differ by enough. If even the lowest drive gives more than half of start_current, then
    //the current only begins to move later on, and what it takes then is still the normal coil
    d = fit_n*fit_ii - fit_i*fit_i;
    if((start_n <= start_fit_to) || ((d < (START_SPREAD*fit_i*fit_i)) && ((fit_n*i) > (1.03f*fit_i))))
    {
        fit_n += 1.0f;
        fit_i += i;
        fit_v += v;
        fit_ii += i*i;
        fit_iv += i*v;
        d = fit_n*fit_ii - fit_i*fit_i;
        fit_slope = 0;
        if(d > (0.0004f*fit_i*fit_i)) fit_slope = (fit_n*fit_iv - fit_i*fit_v)/d;
        if(fit_slope < 0) fit_slope = 0;
        fit_offset = (fit_v - fit_slope*fit_i)/fit_n;
        return 0;
    }
    if(fit_n < 3.0f) return 0;
    if((v - fit_offset - fit_slope*i) > (float)volts_to_filt(config.start_detect)) start_hits++;
    else start_hits = 0;
    return (start_hits >= START_CONFIRM);
}

/* ---- lowest frequency ----

After a spark has hit ground, the arc loads the coil more and more and the frequency slides down. With enough load there
is no frequency left at which the current is in phase, and the bridge loses track of it: bursts of extra switching and
current spikes. Measured on 2026-12-31: 486kHz right after the strike, 330kHz when it went wrong. A long spark that hits
nothing lowers the frequency too, but less. So below min_freq the pulse is over.

Only during the ramp, once per tick. The half period is the one that the phase shift works with, an average of four. It
has to be too long FREQ_TICKS times in a row, so that one missed zero crossing does not end a pulse.

Compared with a scope on 2026-12-31: 363.6kHz was really 361.7, and 390.2 was 390.8. */

static void freq_begin(void)
{
    freq_n = 0;
    freq_longest = 0;
    qcw.freq_point = 0;
    qcw.freq_low = 0;
}

//Returns 1 when the pulse has to end
static uint8 freq_check(void)
{
    uint16 half = params.pwm_top - fb_filter_out + FB_LOST_CLKS;     //see ZCDtoPWM.h
    uint8 i;

    for(i = FREQ_TICKS - 1; i > 0; i--) freq_half[i] = freq_half[i-1];
    freq_half[0] = half;
    if(freq_n < FREQ_TICKS) freq_n++;
    if(freq_n < FREQ_TICKS) return 0;
    for(i = 1; i < FREQ_TICKS; i++)
    {
        if(freq_half[i] < half) half = freq_half[i];    //all of them were at least this long
    }
    if(half > freq_longest)
    {
        freq_longest = half;
        qcw.freq_low = (uint16)(FREQ_CLKS/half);
    }
    return ((config.min_freq != 0) && (((uint32)half*config.min_freq) > FREQ_CLKS));
}

//on to the ramp. It takes over at the drive of the moment, because the first points of a ramp may be too low to keep the spark
static void start_done(int32 drive)
{
    qcw.start_len = start_n;
    ramp.hold = 0;
    ramp.hold_drive = (drive > 0) ? (uint32)drive : 0;
    current_limit_select(0);
    current.limited = 0;
    point = 0;
    play_point();
}

/* Runs every 100uS at interrupt priority 0, which is the same as the UART
   receive interrupt, so an e-stop character can never land half way through this. */
static void qcw_tick(void)
{
    uint16 amps;
    int32 drive;

    qcw_limiter_tick();
    if(comm_mode != COMM_MODE_CONSOLE) return;
    ticks++;
    console_tx_service();

    if(qcw.state == QCW_IDLE) return;

    if(!qcw.armed)
    {
        qcw_halt(HALT_STOP);
        return;
    }
    if(fault_present())
    {
        qcw_halt(HALT_FAULT);
        return;
    }
    if((ticks - link_tick) > ((uint32)QCW_LINK_TIMEOUT_MS*QCW_TICKS_PER_MS))
    {
        qcw_halt(HALT_LINK);
        return;
    }
    if((ticks % (10*QCW_TICKS_PER_MS)) == 0) kick_watchdog();

    period_count++;

    if(qcw.state == QCW_PULSE)
    {
        log_point(&amps, &drive);
        if(!ramp.hold)
        {
            if(current.limited && (qcw.soft_point == 0)) qcw.soft_point = point + 1;
            point++;
        }
        if(current.lost)
        {
            qcw.start_len = ramp.hold ? (start_n + 1) : qcw.start_len;
            qcw.start_result = START_LOST;
            end_pulse();
        }
        else if(limiter_flag)
        {
            if(ramp.hold) qcw.start_len = start_n + 1;
            qcw.limited_count++;
            end_pulse();
        }
        else if(ramp.hold)
        {
            start_n++;
            if(start_check(amps, drive))
            {
                qcw.start_result = START_LIT;
                start_done(drive);
            }
            else if(start_n >= config.start_timeout)
            {
                qcw.start_result = START_MISSED;
                if(config.start_miss) start_done(drive);
                else
                {
                    qcw.start_len = start_n;
                    end_pulse();
                }
            }
            else
            {
                start_drive_set();
            }
        }
        else if(point >= qcw.points)
        {
            end_pulse();
        }
        else if(freq_check())
        {
            qcw.freq_point = point + 1;
            end_pulse();
        }
        else
        {
            play_point();
        }
    }
    else if(period_count >= period_ticks)
    {
        period_count = 0;
        if(pending_points)
        {
            active_tbl ^= 1;
            qcw.points = pending_points;
            pending_points = 0;
        }
        point = 0;
        limiter_flag = 0;
        qcw.pulse_count++;
        qcw.state = QCW_PULSE;
        qcw.bus_start = BUS_FILT_TO_DECIVOLTS(bus_filt);
        ramp.modulation_value_previous = 0;
        qcw.sat_point = 0;
        qcw.soft_point = 0;
        qcw.start_len = 0;
        qcw.start_result = START_NONE;
        freq_begin();
        log_n = 0;
        log_total = current.total;
        log_scale = (uint32)(10.0f*65536.0f/current.counts);
        ramp.hold_drive = 0;
        ramp.hold = (config.start_current != 0);
        if(!ramp.hold) current_limit_select(0);
        //sets up the duty limiter, kicks the watchdog and enables the bridge
        if(ramp.hold)
        {
            start_begin();
        }
        else
        {
            play_point();
        }
        log_drive_total = current.drive_total;
        current_limit_start();
    }
}

void qcw_tick_start(void)
{
    CySysTickStart();
    CySysTickSetReload((BCLK__BUS_CLK__HZ/1000000u)*QCW_TICK_US - 1u);
    CySysTickClear();
    CySysTickSetCallback(0, qcw_tick);
}

uint32 qcw_ticks(void)
{
    return ticks;
}

void qcw_link_alive(void)
{
    link_tick = ticks;
}

uint32 qcw_link_age(void)
{
    return ticks - link_tick;
}

void qcw_halt(uint8 reason)
{
    uint8 s = CyEnterCriticalSection();
    if(qcw.state != QCW_IDLE)
    {
        qcw.halt_reason = reason;
        qcw.halt_event = 1;
    }
    qcw.state = QCW_IDLE;
    outputs_off();
    if(pending_points)      //a ramp was waiting for the next pulse, there isn't going to be one
    {
        active_tbl ^= 1;
        qcw.points = pending_points;
        pending_points = 0;
    }
    CyExitCriticalSection(s);
}

void qcw_limiter_hit(void)
{
    if(qcw.state == QCW_PULSE) limiter_flag = 1;
}

uint8 qcw_arm(void)
{
    if(fault_present()) return QCW_ERR_FAULT;
    qcw.armed = 1;
    return QCW_OK;
}

void qcw_disarm(void)
{
    qcw.armed = 0;
    qcw_halt(HALT_STOP);
}

/* qcw_limiter_tick() would cut a pulse that breaks these limits. Refusing it
   up front is better than silently playing a different ramp than was asked for. */
static uint8 check_limits(uint16 points, uint16 rep, uint8 repeating)
{
    uint32 pulse_10us = ((uint32)points + ((config.start_current != 0) ? config.start_timeout : 0u))*(QCW_TICK_US/10);
    uint32 period_10us;

    if(points == 0) return QCW_ERR_NO_RAMP;
    if(pulse_10us >= config.max_qcw_pw) return QCW_ERR_TOO_LONG;
    if(repeating)
    {
        period_10us = 1000000u/rep;
        if(period_10us > 65535u) period_10us = 65535u;      //the limiter does not count any further
        if((pulse_10us + 5u) >= ((period_10us*config.max_qcw_duty)/1000u)) return QCW_ERR_DUTY;
    }
    return QCW_OK;
}

uint8 qcw_start(uint16 count)
{
    uint8 s;
    uint8 result;

    if(qcw.state != QCW_IDLE) return QCW_ERR_BUSY;
    if(fault_present()) return QCW_ERR_FAULT;
    result = check_limits(qcw.points, qcw.rep, (count != 1));
    if(result != QCW_OK) return result;

    s = CyEnterCriticalSection();
    if(qcw.armed)
    {
        qcw.pulses_left = count;
        qcw.continuous = (count == 0);
        period_count = period_ticks;        //first pulse on the next tick
        link_tick = ticks;
        kick_watchdog();
        int_wd_ClearPending();              //it runs out all the time while idle, don't let an old one stop this run
        qcw.state = QCW_WAIT;
    }
    else
    {
        result = QCW_ERR_NOT_ARMED;
    }
    CyExitCriticalSection(s);
    return result;
}

uint8 qcw_set_rep(uint16 rep)
{
    uint8 s;
    uint8 result;
    if((rep < QCW_REP_MIN)||(rep > QCW_REP_MAX)) return QCW_ERR_RANGE;
    if(qcw.state != QCW_IDLE)
    {
        result = check_limits(qcw.points, rep, 1);
        if((result == QCW_OK) && pending_points) result = check_limits(pending_points, rep, 1);
        if(result != QCW_OK) return result;
    }
    s = CyEnterCriticalSection();
    qcw.rep = rep;
    period_ticks = (10000000u/QCW_TICK_US)/rep;
    CyExitCriticalSection(s);
    return QCW_OK;
}

static uint16 crc16(const uint8 *data, uint16 len)      //CCITT, init 0xFFFF
{
    uint16 crc = 0xFFFF;
    uint8 i;
    while(len--)
    {
        crc ^= (uint16)(*data++)<<8;
        for(i = 0; i < 8; i++)
        {
            crc = (crc & 0x8000) ? ((crc<<1)^0x1021) : (crc<<1);
        }
    }
    return crc;
}

uint16 qcw_active_crc(void)
{
    return crc16(ramp_tbl[active_tbl], qcw.points);
}

uint8 qcw_load(uint16 offset, const uint8 *data, uint8 len)
{
    uint8 i;
    uint8 *dest;
    if(pending_points) return QCW_ERR_BUSY;     //last upload has not been picked up yet
    if(((uint32)offset + len) > QCW_MAX_POINTS) return QCW_ERR_RANGE;
    dest = &ramp_tbl[active_tbl^1][offset];
    for(i = 0; i < len; i++) dest[i] = data[i];
    return QCW_OK;
}

static uint8 activate(uint16 points)
{
    uint8 s;
    uint8 result;
    uint16 i;
    uint8 *tbl = ramp_tbl[active_tbl^1];

    //a zero in the table would switch the bridge off mid ramp
    for(i = 0; i < points; i++)
    {
        if(tbl[i] == 0) return QCW_ERR_RANGE;
    }
    if(qcw.state != QCW_IDLE)
    {
        result = check_limits(points, qcw.rep, 1);
        if(result != QCW_OK) return result;
    }
    s = CyEnterCriticalSection();
    if(qcw.state != QCW_IDLE)
    {
        pending_points = points;
    }
    else
    {
        active_tbl ^= 1;
        qcw.points = points;
    }
    CyExitCriticalSection(s);
    return QCW_OK;
}

uint8 qcw_commit(uint16 points, uint16 crc)
{
    if(pending_points) return QCW_ERR_BUSY;
    if((points == 0)||(points > QCW_MAX_POINTS)) return QCW_ERR_RANGE;
    if(crc16(ramp_tbl[active_tbl^1], points) != crc) return QCW_ERR_CRC;
    return activate(points);
}

uint8 qcw_make_linear(uint8 start_pct, uint8 end_pct, uint16 rise_ms, uint16 hold_ms)
{
    uint32 rise = (uint32)rise_ms*QCW_TICKS_PER_MS;
    uint32 total = rise + (uint32)hold_ms*QCW_TICKS_PER_MS;
    int32 start = ((int32)start_pct*255)/100;
    int32 end = ((int32)end_pct*255)/100;
    int32 v;
    uint32 i;
    uint8 *tbl;

    if(pending_points) return QCW_ERR_BUSY;
    if((start_pct > 100)||(end_pct > 100)||(total == 0)||(total > QCW_MAX_POINTS)) return QCW_ERR_RANGE;
    tbl = ramp_tbl[active_tbl^1];
    for(i = 0; i < total; i++)
    {
        if(i < rise) v = start + ((end - start)*(int32)i)/(int32)rise;
        else v = end;
        if(v < 1) v = 1;
        tbl[i] = (uint8)v;
    }
    return activate((uint16)total);
}

/* [] END OF FILE */
