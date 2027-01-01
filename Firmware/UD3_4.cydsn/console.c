/* ========================================
 * ASCII serial console
 *
 * One command per line. Every command is answered with any number of data
 * lines followed by one line that starts with "ok" or "err".
 * Lines the UD3 sends on its own start with "T," (telemetry) or "!" (events).
 * ESC or Ctrl-C is an emergency stop and is acted on inside the receive
 * interrupt, it does not wait for a line to be finished.
 *
 * Commands may end in *HH, the CRC-8 (polynomial 0x07, init 0) of all
 * characters before the '*' in hex.
 * If it is there it has to be right. After "echo 0" the UD3 adds it to
 * everything it sends. The GUI works that way so that interference from the
 * coil can't turn one command into another.
 * ========================================
*/
#include <device.h>
#include "UD3config.h"
#include "UART1.h"
#include "ZCDtoPWM.h"
#include "interrupter.h"
#include "myeeprom.h"
#include "telemetry.h"
#include "charging.h"
#include "qcw.h"
#include "console.h"

#define LINE_SIZE       100
#define TX_SIZE         4096    //power of 2
#define MAX_ARGS        6

#define CHAR_CTRL_C     0x03
#define CHAR_BS         0x08
#define CHAR_ESC        0x1B
#define CHAR_DEL        0x7F

/* ---------------- transmit ---------------- */

static uint8 tx_buf[TX_SIZE];
static volatile uint16 tx_wr;
static volatile uint16 tx_rd;
static uint8 tx_crc;
static uint8 echo;              //1 = person on a terminal, 0 = program (checksums on, no echo)

void console_tx_service(void)
{
    while((tx_rd != tx_wr) && ((UART_1_TXSTATUS_REG & UART_1_TX_STS_FIFO_FULL) == 0u))
    {
        UART_1_TXDATA_REG = tx_buf[tx_rd];
        tx_rd = (tx_rd + 1) & (TX_SIZE - 1);
    }
}

void console_tx_flush(void)
{
    uint8 s;
    while(tx_rd != tx_wr)
    {
        s = CyEnterCriticalSection();   //the tick does this too
        console_tx_service();
        CyExitCriticalSection(s);
    }
}

static uint8 crc8(uint8 crc, uint8 c)
{
    uint8 i;
    crc ^= c;
    for(i = 0; i < 8; i++)
    {
        crc = (crc & 0x80) ? (uint8)((crc<<1)^0x07) : (uint8)(crc<<1);
    }
    return crc;
}

static void raw_char(uint8 c)
{
    uint16 next = (tx_wr + 1) & (TX_SIZE - 1);
    if(next == tx_rd) return;       //full, never hold up the main loop
    tx_buf[tx_wr] = c;
    tx_wr = next;
}

static void put_char(uint8 c)
{
    tx_crc = crc8(tx_crc, c);
    raw_char(c);
}

static void put_str(const char *s)
{
    while(*s) put_char((uint8)*s++);
}

static void put_uint(uint32 v)
{
    uint8 digits[10];
    uint8 n = 0;
    do
    {
        digits[n++] = '0' + (v % 10);
        v /= 10;
    }while(v);
    while(n) put_char(digits[--n]);
}

static void put_tenths(uint32 v)
{
    put_uint(v/10);
    put_char('.');
    put_uint(v%10);
}

static uint8 hex_digit(uint8 v)
{
    return (v < 10) ? ('0' + v) : ('A' + v - 10);
}

static void put_hex16(uint16 v)
{
    put_char(hex_digit((v>>12) & 0x0F));
    put_char(hex_digit((v>>8) & 0x0F));
    put_char(hex_digit((v>>4) & 0x0F));
    put_char(hex_digit(v & 0x0F));
}

static void end_line(void)
{
    if(!echo)
    {
        raw_char('*');
        raw_char(hex_digit(tx_crc>>4));
        raw_char(hex_digit(tx_crc & 0x0F));
    }
    raw_char('\r');
    raw_char('\n');
    tx_crc = 0;
}

static void put_line(const char *s)
{
    put_str(s);
    end_line();
}

/* Labelled number, used by status and ramp */
static void put_field(const char *name, uint32 v)
{
    put_str(name);
    put_uint(v);
}

/* ---------------- receive ---------------- */

static uint8 line[LINE_SIZE];
static uint8 line_len;
static uint8 line_overflow;
static volatile uint8 line_noise;       //a character arrived damaged
static volatile uint8 estop_event;
static volatile uint8 estop_mark;       //everything received before this point is thrown away
static volatile uint8 trigger_event;    //0 none, 1 released, 2 pressed

static void estop(void)
{
    uint8 s = CyEnterCriticalSection();
    qcw.armed = 0;
    qcw_halt(HALT_ESTOP);
    interrupter1_control_Control = 0;
    if(bus_command != BUS_COMMAND_FAULT) bus_command = BUS_COMMAND_OFF;
    estop_mark = write_ptr;
    estop_event = 1;
    CyExitCriticalSection(s);
}

void console_rx_isr(uint8 status, uint8 data)
{
    if(status & (UART_1_RX_STS_PAR_ERROR|UART_1_RX_STS_STOP_ERROR|UART_1_RX_STS_BREAK|UART_1_RX_STS_OVERRUN))
    {
        line_noise = 1;
        return;
    }
    if((data == CHAR_ESC)||(data == CHAR_CTRL_C))
    {
        estop();
        return;
    }
    buffer[write_ptr] = data;
    write_ptr++;
}

void console_trigger_event(uint8 state)
{
    trigger_event = state ? 2 : 1;
    if((state == 0) && config.ext_trig_enable) qcw_halt(HALT_TRIGGER);
}

/* ---------------- settings ---------------- */

#define APPLY_DRIVE     0   //recalculate the drive timing and current limits
#define APPLY_CHARGER   1   //restart the charger, bus has to be off
#define APPLY_NONE      2   //used directly, or at the next reboot

typedef struct
{
    const char *name;
    void  *ptr;
    uint8  size;        //1 or 2 bytes
    uint8  ee_id;       //eeprom row, same numbers as the binary protocol
    uint8  apply;
    uint16 min;
    uint16 max;
    const char *help;
}param_type;

static const param_type params_table[] =
{
    {"start_freq",      &config.start_freq,     2, SET_RES_FREQ,        APPLY_DRIVE,   300, 10000, "x0.1kHz, startup frequency"},
    {"start_cycles",    &config.start_cycles,   1, SET_LOCK_CYCLES,     APPLY_DRIVE,   0,   60,    "cycles at start_freq before feedback lock, 0 = half a cycle"},
    {"low_lead",        &config.low_lead,       1, SET_LOW_LEAD,        APPLY_DRIVE,   1,   180,   "nS, extra lead for drives below what min_on gives. 1 = none"},
    {"min_on",          &config.min_on,         1, SET_MIN_ON,          APPLY_DRIVE,   12,  40,    "x15.6nS, shortest on-time of the bridge"},
    {"start_current",   &config.start_current,  2, SET_START_CURRENT,   APPLY_DRIVE,   0,   1000,  "A, goes up to this before the ramp until there is a spark. 0 = off"},
    {"start_drive",     &config.start_drive,    2, SET_START_DRIVE,     APPLY_NONE,    1,   400,   "V, highest drive during the start"},
    {"start_rise",      &config.start_rise,     1, SET_START_RISE,      APPLY_NONE,    1,   250,   "x0.1mS, from half of start_current to all of it"},
    {"start_detect",    &config.start_detect,   1, SET_START_DETECT,    APPLY_NONE,    1,   200,   "V, extra drive that counts as a spark"},
    {"start_timeout",   &config.start_timeout,  2, SET_START_TIMEOUT,   APPLY_NONE,    5,   500,   "x0.1mS, longest wait for a spark"},
    {"start_miss",      &config.start_miss,     1, SET_START_MISS,      APPLY_NONE,    0,   1,     "no spark: 0 = end the pulse, 1 = start the ramp anyway"},
    {"lead_time",       &config.lead_time,      2, SET_LEAD_TIME,       APPLY_DRIVE,   1,   5000,  "nS, switch this early"},
    {"ramp_vmax",       &config.ramp_vmax,      2, SET_RAMP_VMAX,       APPLY_NONE,    10,  400,   "V, 100% ramp = full drive from this bus voltage"},
    {"soft_current",    &config.soft_current,   2, SET_SOFT_CURRENT,    APPLY_DRIVE,   1,   5000,  "A, phase shift holds the current here. Above max_qcw_current = off"},
    {"pri_l",           &config.pri_l,          2, SET_PRI_L,           APPLY_DRIVE,   10,  2000,  "x0.1uH, primary inductance, sets how hard soft_current reacts"},
    {"drive_delay",     &config.drive_delay,    2, SET_DRIVE_DELAY,     APPLY_DRIVE,   1,   5000,  "nS, lead_time minus the lead seen at the bridge"},
    {"max_qcw_current", &config.max_qcw_current,2, SET_MAX_QCW_CURRENT, APPLY_DRIVE,   1,   5000,  "A, primary limit in QCW"},
    {"max_qcw_pw",      &config.max_qcw_pw,     2, SET_MAX_QCW_PW,      APPLY_DRIVE,   10,  65000, "x10uS, longest pulse"},
    {"max_qcw_duty",    &config.max_qcw_duty,   2, SET_MAX_QCW_DUTY,    APPLY_DRIVE,   1,   900,   "x0.1%"},
    {"ct1_ratio",       &config.ct1_ratio,      2, SET_CT1_RATIO,       APPLY_DRIVE,   1,   10000, "turns, primary CT"},
    {"ct1_burden",      &config.ct1_burden,     2, SET_CT1_BURDEN,      APPLY_DRIVE,   1,   10000, "x0.1ohm"},
    {"ct2_ratio",       &config.ct2_ratio,      2, SET_CT2_RATIO,       APPLY_DRIVE,   1,   10000, "turns, battery CT"},
    {"ct2_burden",      &config.ct2_burden,     2, SET_CT2_BURDEN,      APPLY_DRIVE,   1,   10000, "x0.1ohm"},
    {"ps_scheme",       &config.PSscheme,       1, SET_PSSCHEME,        APPLY_CHARGER, 0,   3,     "0 battery, 1 SLR boost, 2 mains, 3 auto"},
    {"slr_fswitch",     &config.SLR_Fswitch,    2, SET_SLR_FSWITCH,     APPLY_CHARGER, 50,  5000,  "x0.1kHz"},
    {"batt_lockout_v",  &config.batt_lockout_v, 2, SET_BATT_LOCKOUT_V,  APPLY_NONE,    0,   500,   "V, fault below this"},
    {"temp1_max",       &config.temp1_max,      1, SET_TEMP1_MAX,       APPLY_NONE,    1,   125,   "C"},
    {"temp2_max",       &config.temp2_max,      1, SET_TEMP2_MAX,       APPLY_NONE,    1,   125,   "C"},
    {"temp1_setpoint",  &config.temp1_setpoint, 1, SET_TEMP1_SETPOINT,  APPLY_NONE,    1,   125,   "C, fan on above this"},
    {"ext_trig_enable", &config.ext_trig_enable,1, SET_EXT_TRIG_ENABLE, APPLY_DRIVE,   0,   1,     "1 = trigger input must be on to fire"},
    {"max_tr_pw",       &config.max_tr_pw,      2, SET_MAX_TR_PW,       APPLY_DRIVE,   1,   10000, "uS, DRSSTC mode"},
    {"max_tr_prf",      &config.max_tr_prf,     2, SET_MAX_TR_PRF,      APPLY_DRIVE,   16,  5000,  "Hz, DRSSTC mode"},
    {"max_tr_current",  &config.max_tr_current, 2, SET_MAX_TR_CURRENT,  APPLY_DRIVE,   1,   5000,  "A, DRSSTC mode"},
    {"min_tr_current",  &config.min_tr_current, 1, SET_MIN_TR_CURRENT,  APPLY_DRIVE,   1,   255,   "A, DRSSTC mode"},
    {"max_tr_duty",     &config.max_tr_duty,    2, SET_MAX_TR_DUTY,     APPLY_DRIVE,   1,   500,   "x0.1%, DRSSTC mode"},
    {"min_freq",        &config.min_freq,       2, SET_MIN_FREQ,        APPLY_NONE,    0,   MIN_FREQ_MAX, "x0.1kHz, end the pulse when the frequency drops below this. 0 = off"},
    {"comm_mode",       &config.comm_mode,      1, SET_COMM_MODE,       APPLY_NONE,    1,   2,     "at boot: 1 console, 2 binary"},
};
#define NUM_PARAMS (sizeof(params_table)/sizeof(params_table[0]))

static uint16 param_read(const param_type *p)
{
    return (p->size == 1) ? *(uint8 *)p->ptr : *(uint16 *)p->ptr;
}

static void param_write(const param_type *p, uint16 v)
{
    if(p->size == 1) *(uint8 *)p->ptr = (uint8)v;
    else *(uint16 *)p->ptr = v;
}

static uint16 param_stored(const param_type *p)
{
    const reg8 *ee = (const reg8 *)CYDEV_EE_BASE;
    uint16 v = ee[(uint16)p->ee_id<<4];
    if(p->size == 2) v |= (uint16)ee[((uint16)p->ee_id<<4) + 1]<<8;
    return v;
}

static void param_print(const param_type *p)
{
    put_str("P,");
    put_str(p->name);
    put_field(",", param_read(p));
    put_field(",", p->min);
    put_field(",", p->max);
    put_str((param_read(p) == param_stored(p)) ? ",saved," : ",unsaved,");
    put_line(p->help);
}

/* ---------------- parsing helpers ---------------- */

static uint8 str_eq(const char *a, const char *b)
{
    while(*a && (*a == *b))
    {
        a++;
        b++;
    }
    return (*a == *b);
}

//whole string has to be a number, returns 0 if it isn't
static uint8 parse_uint(const char *s, uint32 *v)
{
    uint32 r = 0;
    uint8 n = 0;
    while(*s)
    {
        if((*s < '0')||(*s > '9')||(n == 9)) return 0;
        r = r*10 + (uint32)(*s++ - '0');
        n++;
    }
    *v = r;
    return (n != 0);
}

//"12" or "12.5", result in tenths
static uint8 parse_tenths(char *s, uint32 *v)
{
    uint32 whole;
    uint32 frac = 0;
    char *dot = s;
    while(*dot && (*dot != '.')) dot++;
    if(*dot == '.')
    {
        *dot = 0;
        if((dot[1] < '0')||(dot[1] > '9')||(dot[2] != 0)) return 0;
        frac = (uint32)(dot[1] - '0');
    }
    if(!parse_uint(s, &whole)) return 0;
    if(whole > 100000u) return 0;
    *v = whole*10 + frac;
    return 1;
}

static uint8 hex_value(uint8 c)     //0xFF if not hex
{
    if((c >= '0')&&(c <= '9')) return c - '0';
    if((c >= 'A')&&(c <= 'F')) return c - 'A' + 10;
    if((c >= 'a')&&(c <= 'f')) return c - 'a' + 10;
    return 0xFF;
}

/* ---------------- commands ---------------- */

static uint32 telemetry_period;     //ticks, 0 = off
static uint32 telemetry_tick;

static const char *halt_names[] = {"none", "done", "stop", "estop", "link lost", "fault", "watchdog", "trigger released"};
static const char *bus_names[] = {"off", "charging", "ready", "temp1 fault", "temp2 fault", "temp3 fault", "battery high", "battery low"};
static const char *state_names[] = {"idle", "running", "running"};

static void qcw_reply(uint8 result)
{
    switch(result)
    {
        case QCW_OK:            put_line("ok"); break;
        case QCW_ERR_NOT_ARMED: put_line("err not armed"); break;
        case QCW_ERR_NO_RAMP:   put_line("err no ramp loaded"); break;
        case QCW_ERR_TOO_LONG:  put_line((config.start_current != 0) ? "err ramp plus start_timeout is longer than max_qcw_pw" : "err ramp is longer than max_qcw_pw"); break;
        case QCW_ERR_DUTY:      put_line("err over max_qcw_duty at this rep rate"); break;
        case QCW_ERR_BUSY:      put_line("err busy"); break;
        case QCW_ERR_FAULT:     put_line("err fault, see status"); break;
        case QCW_ERR_CRC:       put_line("err ramp crc"); break;
        default:                put_line("err out of range"); break;
    }
}

static void print_telemetry(void)
{
    put_field("T,", qcw_ticks()/QCW_TICKS_PER_MS);
    put_field(",", telemetry.bus_v);
    put_field(",", telemetry.batt_v);
    put_field(",", telemetry.batt_i);
    put_field(",", telemetry.avg_power);
    put_field(",", telemetry.temp1);
    put_field(",", telemetry.temp2);
    put_field(",", telemetry.bus_status);
    put_field(",", bus_command);
    put_field(",", bus_fault);
    put_field(",", (UVLO_status_Status != 0));
    put_field(",", qcw.armed);
    put_field(",", (qcw.state != QCW_IDLE));
    put_field(",", qcw.pulse_count);
    put_field(",", qcw.limited_count);
    put_field(",", config.SLR_Vbus);
    put_field(",", qcw.sat_point);
    put_field(",", qcw.bus_start);
    put_field(",", qcw.bus_end);
    put_field(",", qcw.soft_point);
    put_field(",", qcw.i_peak);
    put_field(",", qcw.start_len);
    put_field(",", qcw.start_result);
    put_field(",", qcw.freq_point);
    put_field(",", qcw.freq_low);
    end_line();
}

static void cmd_help(void)
{
    uint8 i;
    static const char *text[] =
    {
        "ESC or Ctrl-C        EMERGENCY STOP: pulses off, disarm, charger off",
        "status               everything at a glance",
        "vbus [V]             bus voltage setpoint, always 50 after a reboot",
        "bus on|off           charger",
        "clear                clear a fault (bus goes to off)",
        "ramp                 show the loaded ramp",
        "ramp s e rise [hold] linear ramp, s and e in % of ramp_vmax, rise and hold in mS",
        "rep [Hz]             pulse rate, 0.1 to 100",
        "arm / disarm",
        "fire                 one pulse",
        "run [n]              n pulses, or until stopped. Hold the space bar to",
        "                     keep it going: it stops after 1S without a character",
        "stop                 stop pulsing, stay armed",
        "log [first count]    current and drive during the last pulse, for the GUI",
        "get [name]           settings: P,name,value,min,max,saved,help",
        "set name value       change a setting (disarmed only)",
        "save                 keep the settings through a reboot",
        "telem mS             telemetry every mS, 0 = off",
        "legacy               switch to the binary protocol until reboot",
        "bootload             restart to receive new firmware (the GUI does this)",
        "reboot, ver, echo 0|1, rl, rc (see CONSOLE.md)",
    };
    for(i = 0; i < sizeof(text)/sizeof(text[0]); i++) put_line(text[i]);
    put_line("ok");
}

static void cmd_status(void)
{
    put_field("bus      ", telemetry.bus_v);
    put_field(" V, setpoint ", config.SLR_Vbus);
    put_str(" V, ");
    put_str((telemetry.bus_status < 8) ? bus_names[telemetry.bus_status] : "?");
    if(bus_command == BUS_COMMAND_ON) put_str(", charger on");
    if(bus_command == BUS_COMMAND_FAULT)
    {
        put_str(", FAULT: ");
        put_str((bus_fault < 8) ? bus_names[bus_fault] : "?");
    }
    end_line();
    put_field("battery  ", telemetry.batt_v);
    put_str(" V, ");
    put_uint(telemetry.batt_i/100);
    put_char('.');
    put_char('0' + (telemetry.batt_i/10)%10);
    put_field(" A, ", telemetry.avg_power);
    put_line(" W");
    put_field("temps    ", telemetry.temp1);
    put_field(" C, ", telemetry.temp2);
    put_line(" C");
    put_str("gate drv ");
    put_line((UVLO_status_Status != 0) ? "ok" : "UNDERVOLTAGE");
    put_str("coil     ");
    put_str(qcw.armed ? "ARMED, " : "disarmed, ");
    put_str(state_names[qcw.state]);
    put_field(", pulses ", qcw.pulse_count);
    put_field(", cut short by limiter ", qcw.limited_count);
    put_str(", last stop: ");
    put_line(halt_names[qcw.halt_reason]);
    put_field("ramp     ", qcw.points/QCW_TICKS_PER_MS);
    put_field(".", qcw.points%QCW_TICKS_PER_MS);
    put_str(" mS at ");
    put_tenths(qcw.rep);
    put_field(" Hz, 100% is ", config.ramp_vmax);
    put_line(" V");
    if(qcw.pulse_count)
    {
        put_str("last     bus ");
        put_tenths(qcw.bus_start);
        put_str(" to ");
        put_tenths(qcw.bus_end);
        put_str(" V");
        if(qcw.sat_point)
        {
            put_str(", bus too low for the ramp from ");
            put_tenths(qcw.sat_point - 1);
            put_str(" mS");
        }
        end_line();
        if(qcw.start_result)
        {
            put_str((qcw.start_result == START_LIT) ? "start    spark after " :
                    (qcw.start_result == START_LOST) ? "start    LOST SYNC, pulse ended. " : "start    NO SPARK in ");
            put_tenths(qcw.start_len);
            put_line(" mS");
        }
        put_str("current  peak ");
        put_tenths(qcw.i_peak);
        put_str(" A");
        if(qcw.soft_point)
        {
            put_str(", held back by soft_current from ");
            put_tenths(qcw.soft_point - 1);
            put_str(" mS");
        }
        end_line();
        if(qcw.freq_low)
        {
            put_str("freq     lowest ");
            put_tenths(qcw.freq_low);
            put_str(" kHz");
            if(qcw.freq_point)
            {
                put_str(", pulse ended by min_freq at ");
                put_tenths(qcw.freq_point - 1);
                put_str(" mS");
            }
            end_line();
        }
    }
    put_line("ok");
}

static void cmd_vbus(uint8 argc, char **argv)
{
    uint32 v;
    if(argc == 2)
    {
        if(!parse_uint(argv[1], &v)||(v < VBUS_SET_MIN)||(v > VBUS_SET_MAX))
        {
            put_field("err range is ", VBUS_SET_MIN);
            put_field(" to ", VBUS_SET_MAX);
            end_line();
            return;
        }
        config.SLR_Vbus = (uint16)v;    //16 bit write, the ADC interrupt sees old or new
    }
    put_field("ok ", config.SLR_Vbus);
    if((config.PSscheme != BAT_BOOST_BUS_SCHEME)&&(config.PSscheme != AC_OR_BATBOOST_SCHEME))
    {
        put_str(" (not used, ps_scheme is not 1)");
    }
    else if(telemetry.bus_v > (config.SLR_Vbus + 5))
    {
        put_field(" (bus is still at ", telemetry.bus_v);
        put_str(" V, nothing but firing or a bleeder will bring it down)");
    }
    end_line();
}

static void cmd_bus(uint8 argc, char **argv)
{
    uint8 s;
    uint8 command;
    uint8 fault;
    if((argc == 2) && str_eq(argv[1], "on")) command = BUS_COMMAND_ON;
    else if((argc == 2) && str_eq(argv[1], "off")) command = BUS_COMMAND_OFF;
    else
    {
        put_line("err use bus on or bus off");
        return;
    }
    s = CyEnterCriticalSection();
    fault = (bus_command == BUS_COMMAND_FAULT);
    if(!fault) bus_command = command;
    CyExitCriticalSection(s);
    put_line(fault ? "err fault, see status" : "ok");
}

static void cmd_get(uint8 argc, char **argv)
{
    uint8 i;
    uint8 found = 0;
    for(i = 0; i < NUM_PARAMS; i++)
    {
        if((argc == 1) || str_eq(argv[1], params_table[i].name))
        {
            param_print(&params_table[i]);
            found = 1;
        }
    }
    put_line(found ? "ok" : "err no such setting");
}

//the drive timing maths wraps around if the lead time gets near half a cycle
static uint8 lead_time_ok(void)
{
    return (config.lead_time < (5000000u/config.start_freq));
}

//The feedback timer can't measure a half period longer than a whole one of start_freq, so stay well away from that
static uint8 min_freq_ok(void)
{
    return ((config.min_freq == 0) || (((uint32)config.min_freq*20u) >= ((uint32)config.start_freq*11u)));
}

static void cmd_set(uint8 argc, char **argv)
{
    uint8 i;
    uint32 v;
    uint16 old;
    const param_type *p = 0;

    if((argc != 3) || !parse_uint(argv[2], &v))
    {
        put_line("err use set name value");
        return;
    }
    for(i = 0; i < NUM_PARAMS; i++)
    {
        if(str_eq(argv[1], params_table[i].name)) p = &params_table[i];
    }
    if(p == 0)
    {
        put_line("err no such setting");
        return;
    }
    if((v < p->min)||(v > p->max))
    {
        put_field("err range is ", p->min);
        put_field(" to ", p->max);
        end_line();
        return;
    }
    if(qcw.armed)
    {
        put_line("err disarm first");
        return;
    }
    if((p->apply == APPLY_CHARGER) && (bus_command == BUS_COMMAND_ON))
    {
        put_line("err bus off first");
        return;
    }
    old = param_read(p);
    param_write(p, (uint16)v);
    if(!lead_time_ok())
    {
        param_write(p, old);
        put_line("err lead_time must be under half a cycle of start_freq");
        return;
    }
    if((p->ptr == &config.min_freq) && !min_freq_ok())
    {
        param_write(p, old);
        put_field("err min_freq has to be 0 or at least ", ((uint32)config.start_freq*11u + 19u)/20u);
        put_line(" with this start_freq");
        return;
    }
    if(p->apply == APPLY_DRIVE)
    {
        system_fault_Control = 0;       //hold the bridge off, the main loop puts it back
        configure_ZCD_to_PWM();
        initialize_interrupter();
    }
    else if(p->apply == APPLY_CHARGER)
    {
        initialize_charging();
    }
    param_print(p);
    put_line("ok");
}

static void cmd_save(void)
{
    uint8 i;
    uint16 v;
    uint8 failed = 0;
    if(qcw.armed)
    {
        put_line("err disarm first");
        return;
    }
    for(i = 0; i < NUM_PARAMS; i++)
    {
        v = param_read(&params_table[i]);
        if(v != param_stored(&params_table[i]))     //each write takes a while and wears the eeprom
        {
            store_setting(params_table[i].ee_id, v);
            if(v != param_stored(&params_table[i])) failed = 1;
        }
    }
    put_line(failed ? "err eeprom write failed" : "ok");
}

static void cmd_ramp(uint8 argc, char **argv)
{
    uint32 v[4] = {0, 0, 0, 0};
    uint8 i;
    uint8 result = QCW_OK;

    if(argc != 1)
    {
        if((argc < 4)||(argc > 5)) result = QCW_ERR_RANGE;
        for(i = 1; (i < argc) && (i < 5); i++)
        {
            if(!parse_uint(argv[i], &v[i-1])||(v[i-1] > 1000)) result = QCW_ERR_RANGE;
        }
        if((v[0] > 100)||(v[1] > 100)) result = QCW_ERR_RANGE;
        if(result == QCW_OK) result = qcw_make_linear((uint8)v[0], (uint8)v[1], (uint16)v[2], (uint16)v[3]);
        qcw_reply(result);
        return;
    }
    put_field("ok ", qcw.points);
    put_str(" ");
    put_hex16(qcw_active_crc());
    put_field(" points of ", QCW_TICK_US);
    put_line(" uS, crc");
}

/* rl offset hexbytes : ramp load */
static void cmd_rl(uint8 argc, char **argv)
{
    uint32 offset;
    uint8 data[LINE_SIZE/2];
    uint8 n = 0;
    uint8 hi;
    uint8 lo;
    const char *s;

    if((argc != 3) || !parse_uint(argv[1], &offset) || (offset >= QCW_MAX_POINTS))
    {
        qcw_reply(QCW_ERR_RANGE);
        return;
    }
    for(s = argv[2]; *s; s += 2)
    {
        hi = hex_value((uint8)s[0]);
        lo = hex_value((uint8)s[1]);        //the terminating zero is not hex, so an odd length fails here
        if((hi > 15)||(lo > 15))
        {
            qcw_reply(QCW_ERR_RANGE);
            return;
        }
        data[n++] = (hi<<4)|lo;
    }
    qcw_reply(qcw_load((uint16)offset, data, n));
}

/* rc points crc : check and use the loaded ramp */
static void cmd_rc(uint8 argc, char **argv)
{
    uint32 points;
    uint16 crc = 0;
    uint8 i;
    uint8 h;

    if((argc != 3) || !parse_uint(argv[1], &points) || (points > QCW_MAX_POINTS))
    {
        qcw_reply(QCW_ERR_RANGE);
        return;
    }
    for(i = 0; i < 4; i++)
    {
        h = hex_value((uint8)argv[2][i]);
        if(h > 15)
        {
            qcw_reply(QCW_ERR_CRC);
            return;
        }
        crc = (crc<<4)|h;
    }
    if(argv[2][4] != 0) qcw_reply(QCW_ERR_CRC);
    else qcw_reply(qcw_commit((uint16)points, crc));
}

static void cmd_rep(uint8 argc, char **argv)
{
    uint32 v;
    uint8 result;
    if(argc == 2)
    {
        if(!parse_tenths(argv[1], &v)||(v > QCW_REP_MAX)) result = QCW_ERR_RANGE;
        else result = qcw_set_rep((uint16)v);
        if(result != QCW_OK)
        {
            qcw_reply(result);
            return;
        }
    }
    put_str("ok ");
    put_tenths(qcw.rep);
    end_line();
}

static void cmd_run(uint8 argc, char **argv)
{
    uint32 n = 0;
    if((argc == 2) && (!parse_uint(argv[1], &n)||(n == 0)||(n > 65535u)))
    {
        qcw_reply(QCW_ERR_RANGE);
        return;
    }
    qcw_reply(qcw_start((uint16)n));
}

static void cmd_telem(uint8 argc, char **argv)
{
    uint32 v;
    if((argc != 2) || !parse_uint(argv[1], &v) || ((v != 0)&&(v < 20)) || (v > 60000u))
    {
        put_line("err 0, or 20 to 60000 mS");
        return;
    }
    telemetry_period = v*QCW_TICKS_PER_MS;
    telemetry_tick = qcw_ticks();
    put_line("ok");
}

/* Restarts into the bootloader, which then waits for the new firmware. Needs a Bootloadable
   component named Bootloadable_1 in the schematic, see CONSOLE.md. */
static void cmd_bootload(void)
{
#if (CYDEV_PROJ_TYPE == CYDEV_PROJ_TYPE_LOADABLE)
    estop();
    //nothing watches the bus while the bootloader runs
    if(telemetry.bus_v > VBUS_BOOTLOAD_MAX)
    {
        put_field("err bus is at ", telemetry.bus_v);
        put_field(" V, has to be under ", VBUS_BOOTLOAD_MAX);
        end_line();
        return;
    }
    put_line("ok");
    console_tx_flush();
    CyDelay(5);
    Bootloadable_1_Load();      //does not return
#else
    put_line("err this firmware was built without the bootloader");
#endif
}

/* log : the last pulse. D,offset,hex lines with 5 digits per 100uS: 3 for the current in 0.1A, 2 for the drive */
//log [first count]: a Bluetooth module loses part of a long recording sent in one go, so it can be fetched in pieces
static void cmd_log(uint8 argc, char **argv)
{
    uint32 first = 0;
    uint32 count = QCW_MAX_POINTS;
    uint16 end;
    uint16 i;
    uint16 amps;
    uint8 drive;
    uint16 points;
    uint32 pulse;
    uint32 wait = qcw_ticks();

    if((argc != 1) && ((argc != 3) || !parse_uint(argv[1], &first) || !parse_uint(argv[2], &count) || (first & 15u)))
    {
        put_line("err log, or log first count. first is a multiple of 16");
        return;
    }
    qcw_log_hold(1);
    points = qcw.log_points;
    pulse = qcw.log_pulse;
    if(first > points) first = points;
    end = (count < (points - first)) ? (uint16)(first + count) : points;
    for(i = (uint16)first; i < end; i++)
    {
        if((i & 15) == 0)
        {
            if(i > first) end_line();
            while((((tx_wr - tx_rd) & (TX_SIZE - 1)) > (TX_SIZE - 200)) && ((qcw_ticks() - wait) < 15000u)) {}   //the tick empties it
            put_field("D,", i);
            put_char(',');
        }
        qcw_log_get(i, &amps, &drive);
        if(amps > 0xFFF) amps = 0xFFF;
        put_char(hex_digit((amps>>8) & 0x0F));
        put_char(hex_digit((amps>>4) & 0x0F));
        put_char(hex_digit(amps & 0x0F));
        put_char(hex_digit(drive>>4));
        put_char(hex_digit(drive & 0x0F));
    }
    if(end > first) end_line();
    qcw_log_hold(0);
    put_field("ok ", pulse);
    put_field(" ", points);
    end_line();
}

static void cmd_version(void)
{
    put_str("ok UD3 " UD3_FW_VERSION " ");
    put_field("points=", QCW_MAX_POINTS);
    put_field(" tick_us=", QCW_TICK_US);
    put_field(" vbus_max=", VBUS_SET_MAX);
    end_line();
}

static void execute(char *s)
{
    char *argv[MAX_ARGS];
    uint8 argc = 0;

    while(*s)
    {
        while(*s == ' ') *s++ = 0;
        if(*s == 0) break;
        if(argc == MAX_ARGS)
        {
            put_line("err too many words");
            return;
        }
        argv[argc++] = s;
        while(*s && (*s != ' ')) s++;
    }
    if(argc == 0) return;

    //commands with arguments
    if(str_eq(argv[0], "vbus") && (argc <= 2))      cmd_vbus(argc, argv);
    else if(str_eq(argv[0], "bus"))                 cmd_bus(argc, argv);
    else if(str_eq(argv[0], "get") && (argc <= 2))  cmd_get(argc, argv);
    else if(str_eq(argv[0], "set"))                 cmd_set(argc, argv);
    else if(str_eq(argv[0], "ramp"))                cmd_ramp(argc, argv);
    else if(str_eq(argv[0], "rl"))                  cmd_rl(argc, argv);
    else if(str_eq(argv[0], "rc"))                  cmd_rc(argc, argv);
    else if(str_eq(argv[0], "rep") && (argc <= 2))  cmd_rep(argc, argv);
    else if(str_eq(argv[0], "run") && (argc <= 2))  cmd_run(argc, argv);
    else if(str_eq(argv[0], "telem"))               cmd_telem(argc, argv);
    else if(str_eq(argv[0], "log"))                 cmd_log(argc, argv);
    else if(str_eq(argv[0], "echo") && (argc == 2) && (argv[1][0] == '0' || argv[1][0] == '1') && (argv[1][1] == 0))
    {
        echo = (argv[1][0] == '1');
        put_line("ok");
    }
    else if(argc != 1)                              put_line("err unknown command, try help");
    //commands without
    else if(str_eq(argv[0], "help") || str_eq(argv[0], "?")) cmd_help();
    else if(str_eq(argv[0], "status"))              cmd_status();
    else if(str_eq(argv[0], "arm"))                 qcw_reply(qcw_arm());
    else if(str_eq(argv[0], "disarm"))
    {
        qcw_disarm();
        put_line("ok");
    }
    else if(str_eq(argv[0], "fire"))                qcw_reply(qcw_start(1));
    else if(str_eq(argv[0], "stop"))
    {
        qcw_halt(HALT_STOP);
        put_line("ok");
    }
    else if(str_eq(argv[0], "save"))                cmd_save();
    else if(str_eq(argv[0], "ver"))                 cmd_version();
    else if(str_eq(argv[0], "clear"))
    {
        uint8 cs = CyEnterCriticalSection();
        if(bus_command == BUS_COMMAND_FAULT) bus_command = BUS_COMMAND_OFF;
        bus_fault = 0;
        CyExitCriticalSection(cs);
        put_line("ok");
    }
    else if(str_eq(argv[0], "legacy"))
    {
        put_line("ok");
        comm_set_mode(COMM_MODE_LEGACY);
    }
    else if(str_eq(argv[0], "bootload"))            cmd_bootload();
    else if(str_eq(argv[0], "reboot"))
    {
        estop();
        put_line("ok");
        console_tx_flush();
        CyDelay(5);
        CySoftwareReset();
    }
    else                                            put_line("err unknown command, try help");
}

/* Checks and removes *HH. Returns 0 if it is there and wrong. */
static uint8 checksum_ok(char *s)
{
    uint8 crc = 0;
    uint8 hi;
    uint8 lo;
    while(*s && (*s != '*')) crc = crc8(crc, (uint8)*s++);
    if(*s == 0) return 1;
    hi = hex_value((uint8)s[1]);
    lo = (hi > 15) ? 0xFF : hex_value((uint8)s[2]);
    if((hi > 15)||(lo > 15)||(s[3] != 0)) return 0;
    *s = 0;
    return (crc == ((hi<<4)|lo));
}

static void prompt(void)
{
    if(!echo) return;
    raw_char('>');
    raw_char(' ');
}

static void line_reset(void)
{
    line_len = 0;
    line_overflow = 0;
    line_noise = 0;
}

static void handle_char(uint8 c)
{
    if((c == '\r')||(c == '\n'))
    {
        if((line_len == 0) && !line_noise && !line_overflow)
        {
            if(echo && (c == '\r'))
            {
                end_line();
                prompt();
            }
            return;
        }
        if(echo) end_line();
        line[line_len] = 0;
        if(line_overflow)                       put_line("err line too long");
        else if(line_noise)                     put_line("err line noise");
        else if(!checksum_ok((char *)line))     put_line("err checksum");
        else                                    execute((char *)line);
        line_reset();
        prompt();
    }
    else if((c == CHAR_BS)||(c == CHAR_DEL))
    {
        if(line_len)
        {
            line_len--;
            if(echo)
            {
                raw_char(CHAR_BS);
                raw_char(' ');
                raw_char(CHAR_BS);
            }
        }
    }
    else if((c == ' ') && (line_len == 0)) {}   //holding the space bar keeps "run" alive
    else if((c < ' ')||(c > '~')) {}
    else if(line_len >= (LINE_SIZE - 1))
    {
        line_overflow = 1;
    }
    else
    {
        line[line_len++] = c;
        if(echo) raw_char(c);
    }
}

static void event(const char *text, const char *detail)
{
    if(echo) end_line();
    put_str("! ");
    put_str(text);
    put_line(detail);
    prompt();
}

void console_service(void)
{
    uint8 c;
    uint8 e;

    while(((read_ptr != write_ptr)||estop_event) && (comm_mode == COMM_MODE_CONSOLE))
    {
        if(estop_event)     //don't run commands that were still waiting when the stop came in
        {
            estop_event = 0;
            read_ptr = estop_mark;
            qcw.halt_event = 0;
            line_reset();
            event("ESTOP", "");
            continue;
        }
        c = buffer[read_ptr];
        read_ptr++;
        qcw_link_alive();
        handle_char(c);
    }
    if(comm_mode != COMM_MODE_CONSOLE) return;

    //A program keeps sending while it is connected, so silence means the radio link or the program is gone.
    //Nobody can press stop any more, so don't leave the charger running. (A person on a terminal is often quiet.)
    if(!echo && (qcw.armed || (bus_command == BUS_COMMAND_ON)) && (qcw_link_age() > ((uint32)LINK_LOST_MS*QCW_TICKS_PER_MS)))
    {
        uint8 s = CyEnterCriticalSection();
        if(bus_command == BUS_COMMAND_ON) bus_command = BUS_COMMAND_OFF;
        CyExitCriticalSection(s);
        qcw_disarm();
        event("link lost, disarmed and charger off", "");
    }
    if(qcw.halt_event)
    {
        qcw.halt_event = 0;
        event("stopped: ", halt_names[qcw.halt_reason]);
    }
    if(trigger_event)
    {
        e = trigger_event;
        trigger_event = 0;
        event("trigger ", (e == 2) ? "on" : "off");
    }
    if(telemetry_period && ((qcw_ticks() - telemetry_tick) >= telemetry_period))
    {
        telemetry_tick += telemetry_period;
        if((qcw_ticks() - telemetry_tick) > telemetry_period) telemetry_tick = qcw_ticks(); //fell behind
        print_telemetry();
    }
}

void console_init(void)
{
    tx_wr = 0;
    tx_rd = 0;
    tx_crc = 0;
    echo = 1;
    telemetry_period = 0;
    estop_event = 0;
    trigger_event = 0;
    qcw.halt_event = 0;
    line_reset();
    end_line();
    put_line("UD3 " UD3_FW_VERSION " console, type help");
    prompt();
}

/* [] END OF FILE */
