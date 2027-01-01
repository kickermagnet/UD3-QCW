/* ========================================
 * QCW ramp player
 *
 * Plays a stored ramp (one modulation value per 100uS) from the SysTick
 * interrupt, so the pulse shape does not depend on serial link timing.
 * Only used in console mode; the legacy binary protocol still streams its
 * own modulation values straight into ramp_control().
 * ========================================
*/
#ifndef QCW_H
#define QCW_H

#include <cytypes.h>

#define QCW_TICK_US         100     //one ramp point per tick
#define QCW_TICKS_PER_MS    (1000/QCW_TICK_US)
#define QCW_MAX_POINTS      1000    //100mS
#define QCW_LINK_TIMEOUT_MS 1000    //pulses stop if nothing is received for this long
#define LINK_LOST_MS        3000    //a GUI or phone (echo 0) gone for this long: disarm and charger off
#define QCW_REP_MIN         1       //0.1Hz units
#define QCW_REP_MAX         1000

//qcw.state
#define QCW_IDLE            0
#define QCW_WAIT            1       //running, between pulses
#define QCW_PULSE           2       //running, pulse in progress

//qcw.start_result
#define START_NONE          0       //no separate start, the pulse began with the ramp
#define START_LIT           1       //spark detected
#define START_MISSED        2       //start_timeout ran out first
#define START_LOST          3       //pulse cut short, the bridge got out of step with the current

//why the last run ended
#define HALT_NONE           0
#define HALT_DONE           1
#define HALT_STOP           2
#define HALT_ESTOP          3
#define HALT_LINK           4
#define HALT_FAULT          5
#define HALT_WATCHDOG       6
#define HALT_TRIGGER        7

//results from the qcw_xxx calls
#define QCW_OK              0
#define QCW_ERR_NOT_ARMED   1
#define QCW_ERR_NO_RAMP     2
#define QCW_ERR_TOO_LONG    3       //longer than max_qcw_pw
#define QCW_ERR_DUTY        4       //over max_qcw_duty at this rep rate
#define QCW_ERR_BUSY        5
#define QCW_ERR_FAULT       6
#define QCW_ERR_RANGE       7
#define QCW_ERR_CRC         8

typedef struct
{
    uint8  armed;
    uint8  state;
    uint8  halt_reason;
    uint8  halt_event;      //set when a run ends, cleared by whoever reports it
    uint8  continuous;
    uint16 pulses_left;
    uint16 rep;             //0.1Hz
    uint16 points;          //length of the active ramp
    uint32 pulse_count;     //since boot
    uint16 sat_point;       //last pulse: where the ramp first asked for more than the bus had, in points + 1. 0 = never
    uint16 bus_start;       //last pulse: bus voltage, 0.1V
    uint16 bus_end;
    uint16 soft_point;      //last pulse: where the soft current limit first stepped in, in points + 1. 0 = never
    uint16 i_peak;          //last pulse: highest primary current, 0.1A
    uint16 start_len;       //last pulse: ticks before the ramp began
    uint8  start_result;    //last pulse: START_xxx
    uint16 log_points;      //length of the recording of the last pulse, start_len included
    uint32 log_pulse;       //which pulse that was
    uint32 limited_count;   //pulses cut short by the pulsewidth/duty limiter
    uint16 freq_point;      //last pulse: where min_freq ended it, in points + 1. 0 = it did not
    uint16 freq_low;        //last pulse: lowest frequency during the ramp, Hz*100, the way min_freq sees it. 0 = no ramp
}qcw_struct;
extern volatile qcw_struct qcw;

void   qcw_tick_start(void);
uint32 qcw_ticks(void);
void   qcw_link_alive(void);
uint32 qcw_link_age(void);          //ticks since qcw_link_alive()

uint8  qcw_arm(void);
void   qcw_disarm(void);
uint8  qcw_start(uint16 count);     //0 = run until stopped
void   qcw_halt(uint8 reason);      //safe from any context
void   qcw_limiter_hit(void);       //from qcw_limiter_tick()
uint8  qcw_set_rep(uint16 rep);

//ramp loading: write points, then commit. The active ramp is untouched until commit succeeds
uint8  qcw_load(uint16 offset, const uint8 *data, uint8 len);
uint8  qcw_commit(uint16 points, uint16 crc);
uint8  qcw_make_linear(uint8 start_pct, uint8 end_pct, uint16 rise_ms, uint16 hold_ms);
uint16 qcw_active_crc(void);

//Recording of the last pulse, one entry per 100uS: primary current in 0.1A, drive in 1/255 of ramp_vmax.
//Hold it while reading, or the next pulse replaces it
void   qcw_log_hold(uint8 hold);
void   qcw_log_get(uint16 i, uint16 *amps, uint8 *drive);

#endif
//[] END OF FILE
