#include <device.h>
#include <math.h>
#include "ZCDtoPWM.h"
#include "UD3config.h"
#include "UART1.h"
#include "interrupter.h"
#include "midi_periods.h"
#include "qcw.h"
#include "console.h"
#include "analogs.h"

uint16 int1_prd, int1_cmp, int2_prd, int2_cmp, int3_prd, int3_cmp;

uint16 min_tr_prd;

CY_ISR(int_wd_ISR)
{
    interrupter1_control_Control = 0;
    QCW_enable_Control = 0;
    ramp.modulation_value = 0;
    if(comm_mode == COMM_MODE_CONSOLE) qcw_halt(HALT_WATCHDOG);
    midi_all_sounds_off();
}

CY_ISR(ext_trig_on_ISR)
{
    if(ext_trig_runs_CW)
    {
	    ramp.modulation_value = 20;
	    ramp_control();
	}
	
	// Send message indicating that the trigger is engaged
	if(comm_mode == COMM_MODE_CONSOLE)
	{
		console_trigger_event(1);
	}
	else
	{
		UART_1_PutChar(ASYNC_MSG_EXT_TRIG);
		UART_1_PutChar(0x01);
	}
}   

CY_ISR(ext_trig_off_ISR)
{
	// Send message indicating that the trigger is disengaged
	if(comm_mode == COMM_MODE_CONSOLE)
	{
		console_trigger_event(0);
	}
	else
	{
		UART_1_PutChar(ASYNC_MSG_EXT_TRIG);
		UART_1_PutChar(0x00);
	}
    QCW_enable_Control = 0;
}

/* Pulse length and duty limit for QCW, called every 100uS in both protocols. This used to be a 16 bit PWM in the
   schematic, but all that did was raise the interrupt that switched the bridge off. The part that does not need the
   processor is interrupter_watchdog, and that has not changed. */
static uint16 qcw_since_start = QCW_PERIOD_MAX;     //ticks, stops counting at QCW_PERIOD_MAX
static uint16 qcw_on_ticks;
static uint16 qcw_on_max;

void qcw_limiter_tick(void)
{
    if(qcw_since_start < QCW_PERIOD_MAX) qcw_since_start++;
    if(QCW_enable_Control == 0) return;
    qcw_on_ticks++;
    if(qcw_on_ticks <= qcw_on_max) return;
    if(ext_trig_runs_CW)
    {
        ramp.modulation_value = 0;
        ramp_control();
    }
    QCW_enable_Control = 0;
    qcw_limiter_hit();
}

//a pulse is starting: how long it may be follows from the time since the last one started
static void qcw_limiter_start(void)
{
    uint32 pw = ((uint32)qcw_since_start*config.max_qcw_duty)/1000u;
    uint32 max = config.max_qcw_pw/(QCW_TICK_US/10u);
    if(pw > max) pw = max;
    if(pw == 0) pw = 1;
    qcw_on_max = (uint16)pw;
    qcw_on_ticks = 0;
    qcw_since_start = 0;
}

CY_ISR(OCD_ISR)
{
    //QCW_enable_Control = 0;
}

void initialize_interrupter (void)
{
    //over current detection
    OCD_StartEx(OCD_ISR);
    
    //initialize the PWM generators for safe PW and PRD
    interrupter1_WritePeriod(65000);
    interrupter1_WriteCompare2(65000);
    interrupter1_WriteCompare1(64999);

    int1_prd = 65000;
    int1_cmp = 64999;
    int2_prd = 65000;
    int2_cmp = 64999;
    ramp.modulation_value = 0;
    ramp.modulation_value_previous = 0;

    //Start up timers
    interrupter1_Start();
    interrupter_watchdog_Start();
    interrupter_watchdog_WriteCompare(255 - WATCH_DOG_PERIOD);
    
    int_wd_StartEx(int_wd_ISR);
    
	// Enable external trigger interrupt (rising edge)
    ext_trig_on_StartEx(ext_trig_on_ISR);
	
	// Enable external trigger interrupt (falling edge)
    ext_trig_off_StartEx(ext_trig_off_ISR);
	
    if(config.ext_trig_enable)
    {
        trigger_bypass_Write(0);        //0 enables the trigger input, 1 bypasses it so the interrupter can always run
    }
    else
    {
        trigger_bypass_Write(1);
    }
    
    interrupter[0].volume = 127;
    interrupter[1].volume = 127;
    interrupter[0].pitch_bend = 8192;
    interrupter[1].pitch_bend = 8192;
    
    params.min_tr_prd = INTERRUPTER_CLK_FREQ/config.max_tr_prf;
        
    //this function runs after every settings change, but the DMA only needs setting up once.
    //Doing it every time used up 4 more transaction descriptors each time until there were none left
    static uint8 dma_ready = 0;
    if(dma_ready) return;
    dma_ready = 1;

    /* Variable declarations for int1_dma */
    uint8 int1_dma_Chan;
    uint8 int1_dma_TD[4];
    int1_dma_Chan = int1_dma_DmaInitialize(int1_dma_BYTES_PER_BURST, int1_dma_REQUEST_PER_BURST, 
        HI16(int1_dma_SRC_BASE), HI16(int1_dma_DST_BASE));
    int1_dma_TD[0] = CyDmaTdAllocate();
    int1_dma_TD[1] = CyDmaTdAllocate();
    int1_dma_TD[2] = CyDmaTdAllocate();
    int1_dma_TD[3] = CyDmaTdAllocate();
    CyDmaTdSetConfiguration(int1_dma_TD[0], 2, int1_dma_TD[1], int1_dma__TD_TERMOUT_EN | TD_AUTO_EXEC_NEXT);
    CyDmaTdSetConfiguration(int1_dma_TD[1], 2, int1_dma_TD[2], int1_dma__TD_TERMOUT_EN | TD_AUTO_EXEC_NEXT);
    CyDmaTdSetConfiguration(int1_dma_TD[2], 2, int1_dma_TD[3], int1_dma__TD_TERMOUT_EN | TD_AUTO_EXEC_NEXT);
    CyDmaTdSetConfiguration(int1_dma_TD[3], 2, int1_dma_TD[0], int1_dma__TD_TERMOUT_EN);
    CyDmaTdSetAddress(int1_dma_TD[0], LO16((uint32)&int1_prd), LO16((uint32)interrupter1_PERIOD_LSB_PTR));
    CyDmaTdSetAddress(int1_dma_TD[1], LO16((uint32)&int1_cmp), LO16((uint32)interrupter1_COMPARE1_LSB_PTR));
    CyDmaTdSetAddress(int1_dma_TD[2], LO16((uint32)&int1_prd), LO16((uint32)interrupter1_COMPARE2_LSB_PTR));
    CyDmaTdSetAddress(int1_dma_TD[3], LO16((uint32)&int1_prd), LO16((uint32)interrupter1_COUNTER_LSB_PTR));
    CyDmaChSetInitialTd(int1_dma_Chan, int1_dma_TD[0]);
    CyDmaChEnable(int1_dma_Chan, 1);
   
}

/* ---- ramp value to phase shift ----

The ramp asks for a voltage: 255 is the drive that a bus of config.ramp_vmax volts gives at full on-time.

What drives the tank is the part of the bridge voltage that is in phase with the primary current. The bridge
turns on a fixed time before the current crosses zero (the lead), and the phase shift only moves the turn-off,
so voltage and current slide apart as the on-time gets shorter. With D = on-time as a fraction of half a cycle
and th = the lead as an angle, the in-phase part is

    Vbus * 4/pi * sin(pi*D/2) * sin(pi*D/2 - th)  =  Vbus * 2/pi * (cos(th) - cos(pi*D - th))

and as a fraction r of what the same bus gives at D = 1, solved for D:

    pi*D = th + acos(cos(th)*(1 - 2*r))         r = ramp/255 * ramp_vmax/Vbus

Checked against a scope capture from 2026-12-27: 0.6V rms error with a 50V bus. */

//acos(1 - 2*i/256)/pi, 65535 = 1
static const uint16 acos_tbl[257] =
{
    0, 2609, 3692, 4525, 5229, 5850, 6412, 6931, 7414, 7869, 8300, 8711,
    9105, 9483, 9848, 10200, 10542, 10874, 11197, 11512, 11819, 12119, 12413, 12701,
    12983, 13260, 13532, 13799, 14063, 14322, 14577, 14828, 15077, 15321, 15563, 15802,
    16037, 16270, 16501, 16729, 16954, 17178, 17399, 17618, 17835, 18050, 18263, 18474,
    18684, 18892, 19098, 19303, 19506, 19708, 19909, 20108, 20305, 20502, 20697, 20891,
    21084, 21276, 21467, 21656, 21845, 22033, 22219, 22405, 22590, 22774, 22958, 23140,
    23322, 23502, 23683, 23862, 24041, 24219, 24396, 24573, 24749, 24924, 25099, 25274,
    25447, 25621, 25793, 25966, 26138, 26309, 26480, 26650, 26820, 26990, 27159, 27328,
    27496, 27665, 27832, 28000, 28167, 28334, 28501, 28667, 28833, 28999, 29164, 29330,
    29495, 29660, 29824, 29989, 30153, 30317, 30481, 30645, 30809, 30973, 31136, 31300,
    31463, 31626, 31789, 31952, 32116, 32279, 32442, 32605, 32768, 32930, 33093, 33256,
    33419, 33583, 33746, 33909, 34072, 34235, 34399, 34562, 34726, 34890, 35054, 35218,
    35382, 35546, 35711, 35875, 36040, 36205, 36371, 36536, 36702, 36868, 37034, 37201,
    37368, 37535, 37703, 37870, 38039, 38207, 38376, 38545, 38715, 38885, 39055, 39226,
    39397, 39569, 39742, 39914, 40088, 40261, 40436, 40611, 40786, 40962, 41139, 41316,
    41494, 41673, 41852, 42033, 42213, 42395, 42577, 42761, 42945, 43130, 43316, 43502,
    43690, 43879, 44068, 44259, 44451, 44644, 44838, 45033, 45230, 45427, 45626, 45827,
    46029, 46232, 46437, 46643, 46851, 47061, 47272, 47485, 47700, 47917, 48136, 48357,
    48581, 48806, 49034, 49265, 49498, 49733, 49972, 50214, 50458, 50707, 50958, 51213,
    51472, 51736, 52003, 52275, 52552, 52834, 53122, 53416, 53716, 54023, 54338, 54661,
    54993, 55335, 55687, 56052, 56430, 56824, 57235, 57666, 58121, 58604, 59123, 59685,
    60306, 61010, 61843, 62926, 65535
};

/* ---- less than the shortest on-time ----

The on-time does not go under pwmb_start_psb_val clocks. With the bridge switching on just before the current crosses
zero, most of such a pulse still lands after the crossing and drives the tank: 45A was measured on a coil without load
with the ramp at zero and a 400V bus. To get below that, the on-time stays at the minimum and the whole pulse moves
forward, until as much of it is before the crossing as after it. That is done with the period of PWMA: a shorter period
makes it fire that much sooner. A little further and the bridge takes energy out of the tank, which the current limit
uses to get rid of a current that is too high. low_lead says how far it may move. */

#define LAW_EXTRA_MAX   12u             //PWM clocks

static uint32 law_lead;     //lead in PWM clocks, x65536
static uint32 law_offset;   //(1 - cos(th))/2, x65536
static uint32 law_gain;     //cos(th), x65536
static int32 law_floor;     //drive that the shortest on-time gives, x32768. Below this the pulse moves forward
static uint32 law_extra;    //low_lead, PWM clocks
static int32 law_forward;   //PWM clocks to move per unit of drive, x65536
static int32 law_lowest;    //drive with all of low_lead, x32768. Negative: takes energy out of the tank

/* ---- soft current limit ----

ADC_DelSig measures the rectified CT1 signal. It is an averaging converter, so with a few hundred kHz going in, what
comes out is the average of the rectified current: 2/pi of its amplitude. Every 11 to 15uS a PI controller works out how much drive keeps the current at soft_current. The bridge gets that or what the ramp asks for,
whichever is less. The controller never goes above the ramp, so it takes over and hands back without a step.

The current in a tank driven at resonance grows by V/(2*L) amps per second, so the gain follows from the primary
inductance, the CT and the bus voltage. The comparator limit (max_qcw_current) does not depend on any of this. */

#if (ADC_DelSig_CFG1_SRATE < 60000)
#error "ADC_DelSig is too slow for the current limit: open it in the schematic and set the conversion rate to 60000 or more"
#endif
#if (ADC_DelSig_CFG1_RESOLUTION != 12)
#error "ADC_DelSig has to be 12 bits"
#endif

#define LIM_SHIFT       11              //the controller works with x32768 << 11
#define LIM_BANDWIDTH   18000.0f        //rad/S. Tried on a model of two coupled tanks: still stable at twice this, and with pri_l 2.5 times too high
#define LIM_INTEGRAL    10000u          //rad/S
#define LIM_KI_DIV      (ADC_DelSig_CFG1_SRATE/(LIM_SUM*LIM_INTEGRAL))
#define LIM_KP_MAX      200000u         //keeps the controller inside 32 bits
#define LIM_NONE        32768u

volatile current_struct current;

static volatile int32 drive_ramp;       //what the ramp asks for: fraction of what the bus can give, x32768
static volatile uint16 drive_half;      //half period, PWM clocks
static uint32 lim_k0;                   //gain, still to be divided by the bus voltage
static volatile int32 lim_kp;
static volatile int32 lim_target;       //in counts, sum of LIM_SUM results. 0 = off
static int32 lim_target_run;            //soft_current
static int32 lim_target_start;          //start_current
static int32 lim_x;                     //integrator
static int32 lim_first;
static int32 lim_zero;                  //ADC result without current
#define BRIDGE_EXTRA    ((uint32)(BRIDGE_EXTRA_CLKS*65536.0f))  //see ZCDtoPWM.h
static uint32 on_rest;                  //what is left after rounding the on-time to whole clocks, x65536
static uint32 extra_rest;               //same for the extra lead
static uint8 lim_n;
static int32 lim_last;
static uint8 lim_wrong;                 //steps in a row that the current went up with the drive at its lowest
#define LIM_WRONG_MAX   3u

static int32 amps_to_target(uint16 amps)
{
    float k = (float)amps*current.counts*LIM_SUM;
    return (k > 4090.0f*LIM_SUM) ? 0 : (int32)k;    //more than the ADC can ever show: 0 = off
}

//call after lead_time, drive_delay, start_freq or anything about CT1 or the soft limit changed
void ramp_law_init(void)
{
    float half = (float)params.start_half;
    float end;
    float lead = ((float)config.lead_time - (float)config.drive_delay)*(CPU_CLK_FREQ/1.0e9f);
    float c;
    float k;
    if(lead < 0) lead = 0;
    if(lead > half/3) lead = half/3;
    c = cosf(3.14159265f*lead/half);
    law_lead = (uint32)(lead*65536.0f);
    law_offset = (uint32)((1.0f - c)*32768.0f);
    law_gain = (uint32)(c*65536.0f);

    //angle where the shortest pulse ends, and what moving it by one clock is worth
    end = 3.14159265f*((float)params.pwmb_start_psb_val + BRIDGE_EXTRA_CLKS - lead)/half;
    k = 32768.0f*(1.0f - cosf(end)/c)/2.0f;
    law_floor = (int32)k;
    k = 32768.0f*(sinf(3.14159265f*lead/half) + sinf(end))*3.14159265f/half/(2.0f*c);
    law_forward = (int32)(65536.0f/k);
    law_extra = ((uint32)config.low_lead*(CPU_CLK_FREQ/1000000u) + 500u)/1000u;
    if(law_extra > LAW_EXTRA_MAX) law_extra = LAW_EXTRA_MAX;
    law_lowest = law_floor - (int32)(k*(float)law_extra);
    if(law_lowest > 0) law_lowest = 0;

    //counts per amp
    current.counts = 0.63662f*((float)config.ct1_burden/10.0f)/(float)config.ct1_ratio*ADC_DelSig_CFG1_COUNTS_PER_VOLT;
    lim_target_run = amps_to_target(config.soft_current);
    lim_target_start = amps_to_target(config.start_current);
    lim_target = lim_target_run;
    //volts per amp the controller has to answer with, as a fraction of 4/pi*cos(th)*Vbus
    k = LIM_BANDWIDTH*2.0f*((float)config.pri_l*1.0e-7f)/(1.27324f*c)/(current.counts*LIM_SUM);
    k = k*(32768.0f*(1u<<LIM_SHIFT))*((float)BUS_FILT_NUM/BUS_FILT_DEN);
    lim_k0 = (k > 4.0e9f) ? 4000000000u : (uint32)k;
}

#pragma GCC push_options
#pragma GCC optimize ("O2")     //runs up to 90000 times a second during a pulse

//moves the turn-on forward by this many PWM clocks. The DMA that sets up PWMA for the next pulse uses pwma_start_prd
static void lead_apply(uint32 extra)
{
    uint16 prd = params.pwma_run_prd - (uint16)extra;
    if(prd == params.pwma_start_prd) return;
    params.pwma_start_prd = prd;
    PWMA_WritePeriod(prd);
}

/* Sets the PWMB compare value, which DMA hands to the PWM every cycle. r is the drive as a fraction of what the bus can
   give, x32768. It can be negative, down to law_lowest */
static void drive_apply(int32 r)
{
    uint32 half = drive_half;
    int32 s;
    uint32 u;
    uint32 on;
    uint32 extra = 0;

    current.drive_total += (1u<<24) + (uint32)(r + DRIVE_OFFSET);   //same idea as current.total

    if((r < law_floor) && (comm_mode == COMM_MODE_CONSOLE))
    {
        extra = (uint32)((law_floor - r)*law_forward) + extra_rest;
        extra_rest = extra & 0xFFFF;
        extra >>= 16;
        if(extra > law_extra) extra = law_extra;
    }
    lead_apply(extra);

    s = (int32)law_offset + ((r*(int32)(law_gain>>1))>>14);     //0 to 65536
    u = (s < 0) ? 0 : (uint32)s;
    if(u > 65535) u = 65535;
    on = acos_tbl[u>>8] + (((uint32)(acos_tbl[(u>>8) + 1] - acos_tbl[u>>8])*(u & 0xFF))>>8);
    //One clock is worth 1 to 2% of the bus voltage, which would make steps in the current. Carrying the remainder over to
    //the next time makes the bridge alternate between two values that average out right, faster than the tank can follow
    on = law_lead + on*half + on_rest;
    on = (on > BRIDGE_EXTRA) ? (on - BRIDGE_EXTRA) : 0;     //the bridge adds this by itself
    on_rest = on & 0xFFFF;
    on >>= 16;

    if(on < params.pwmb_start_psb_val) on = params.pwmb_start_psb_val;
    ramp.shift_period = on;
    //So close to half a period that the next switching comes first: full on-time
    if(on > (half - FB_LOST_CLKS - 4)) params.pwmb_psb_val = 4;
    else params.pwmb_psb_val = params.pwm_top - on;
}

/* Only enabled during a pulse. Priority 1: below the tick and the e-stop, above everything else. The tick can come in
   between, so the two only share single words */
CY_ISR(current_ISR)
{
    int32 sample = (int32)(int16)CY_GET_REG16(ADC_DelSig_DEC_SAMP_16B_PTR) - lim_zero;
    int32 want;
    int32 x;
    int32 out;
    int32 error;

    if(sample < 0) sample = 0;
    current.total += (1u<<24) + (uint32)sample;     //count on top, sum below. The tick takes the difference with last time

#if (LIM_SUM > 1)
    lim_first += sample;
    lim_n++;
    if(lim_n < LIM_SUM) return;
    sample = lim_first;
    lim_first = 0;
    lim_n = 0;
#endif
    if(sample > current.peak) current.peak = sample;

    want = drive_ramp*(1<<LIM_SHIFT);
    error = lim_target - sample;
    x = lim_x + error*(lim_kp/(int32)LIM_KI_DIV);
    if(x > want) x = want;      //ready to take over at the drive of the moment
    if(x < (law_lowest*(1<<LIM_SHIFT))) x = law_lowest*(1<<LIM_SHIFT);
    lim_x = x;
    out = x + error*lim_kp;

    //The feedback does not know which way round the bridge is, only when the current crosses zero. If it slips by half a
    //cycle at a very low drive, then the drive that should take energy out puts it in. Normally that rights itself,
    //because the current drops and starts again, but not when the limit keeps asking for less. So: too much current,
    //lowest drive, and still going up quickly means that this pulse is over
    if((out <= (law_lowest*(1<<LIM_SHIFT))) && (sample > (lim_target + lim_target/4)) && (sample > (lim_last + lim_target/16)) && lim_target)
    {
        lim_wrong++;
        if(lim_wrong >= LIM_WRONG_MAX)
        {
            QCW_enable_Control = 0;
            current.lost = 1;
        }
    }
    else lim_wrong = 0;
    lim_last = sample;

    if((out >= want)||(lim_target == 0))
    {
        current.limit = LIM_NONE;
        drive_apply(drive_ramp);
        return;
    }
    if(out < (law_lowest*(1<<LIM_SHIFT))) out = law_lowest*(1<<LIM_SHIFT);
    current.limited = 1;
    current.limit = (out < 0) ? 0 : ((uint32)out>>LIM_SHIFT);
    drive_apply(out>>LIM_SHIFT);
}

#pragma GCC pop_options

//around every pulse, from qcw.c. Without the start the bridge simply follows the ramp
void current_limit_start(void)
{
    current.limit = LIM_NONE;
    current.limited = 0;
    current.peak = 0;
    lim_x = drive_ramp*(1<<LIM_SHIFT);
    lim_n = 0;
    lim_first = 0;
    lim_wrong = 0;
    lim_last = 0;
    current.lost = 0;
    CyIntClearPending(ADC_DelSig_IRQ__INTC_NUMBER);
    CyIntEnable(ADC_DelSig_IRQ__INTC_NUMBER);
}

void current_limit_stop(void)
{
    CyIntDisable(ADC_DelSig_IRQ__INTC_NUMBER);
    current.limit = LIM_NONE;
    lead_apply(0);              //DRSSTC mode uses PWMA too
}

//0: soft_current, otherwise this part of start_current, x256
void current_limit_select(uint16 start)
{
    lim_target = start ? ((lim_target_start*start)>>8) : lim_target_run;
}

//the ADC runs all the time, so that its filter has settled when a pulse starts
void initialize_current(void)
{
    uint8 i;
    int32 sum = 0;

    ADC_DelSig_Start();
    CyIntDisable(ADC_DelSig_IRQ__INTC_NUMBER);
    (void)CyIntSetVector(ADC_DelSig_IRQ__INTC_NUMBER, current_ISR);
    CyIntSetPriority(ADC_DelSig_IRQ__INTC_NUMBER, 1);
    ADC_DelSig_StartConvert();

    //the bridge is still off, so whatever comes out now is zero. Depending on the input range that is not always 0
    CyDelayUs(500);
    for(i = 0; i < 64; i++)
    {
        CyDelayUs(20);
        sum += (int16)CY_GET_REG16(ADC_DelSig_DEC_SAMP_16B_PTR);
    }
    lim_zero = sum/64;
}

//Drive for the current ramp value and bus voltage
static void set_phase_shift(uint16 half_period)
{
    uint32 ratio = 32768;       //ramp_vmax/Vbus, x32768
    int32 r;
    uint32 kp;
    uint16 bus = (bus_filt != 0) ? bus_filt : 1;

    if(comm_mode == COMM_MODE_CONSOLE)  //the control box has no ramp_vmax, for it 255 stays "all the bus can give"
    {
        ratio = (((uint32)config.ramp_vmax*BUS_FILT_NUM/BUS_FILT_DEN)<<15)/bus;
        if(ratio > (255u<<15)) ratio = 255u<<15;    //keeps the next line inside 32 bits
    }
    r = (int32)(((ramp.modulation_value > 255) ? 255u : ramp.modulation_value)*ratio/255u);
    if(ramp.hold)
    {
        //Start of the pulse, the ramp has not begun. This goes up from below zero, because the current from the first
        //half cycles is there already and the current limit needs about 50uS to see it
        r = (int32)((ramp.hold_drive<<15)/bus);
        r = law_lowest/2 + ((r - law_lowest/2)*(int32)ramp.hold_part)/256;
    }
    else if(ramp.hold_drive)
    {
        //the ramp has begun, but starts below what keeps the spark going: stay there until the ramp catches up
        int32 keep = (int32)((ramp.hold_drive<<15)/bus);
        if(r < keep) r = keep;
        else ramp.hold_drive = 0;
    }
    ramp.saturated = (r > 32768);
    if(r > 32768) r = 32768;

    kp = lim_k0/bus;
    lim_kp = (int32)((kp > LIM_KP_MAX) ? LIM_KP_MAX : kp);
    drive_half = half_period;
    drive_ramp = r;
    if((current.limit == LIM_NONE)||(r < (int32)current.limit)) drive_apply(r);     //otherwise the current limit has it
}

void ramp_control(void)
{
    if(ramp.modulation_value != 0)
    {
        if(ramp.modulation_value_previous == 0)   //indicates a new QCW pulse starting
        {
			//The phase shift comes first: the bridge uses it from the moment the start is over. It has to be the first value
			//of the ramp, because it stays in use until the next update. There is no feedback yet, so the half period
			//comes from start_freq
			current.limit = LIM_NONE;
			prime_feedback();
			set_phase_shift(params.start_half);
#ifdef HAS_START_OSC
			params.pwmb_start_cmp = params.pwmb_psb_val;    //START_OSC keeps the time, so PWMB can shift the phase from the first cycle
#endif
			//the next stuff is time sensitive, so disable interrupts to avoid glitches
			CyGlobalIntDisable;
            qcw_limiter_start();
            //now enable the QCW interrupter
            QCW_enable_Control = 1;
            watchdog_reset_Control = 1;
            watchdog_reset_Control = 0;
			CyGlobalIntEnable;
        }
		else
		{
			//the bus voltage and the measured period move during the pulse, so this is worked out again every time
			set_phase_shift(params.pwm_top - fb_filter_out + FB_LOST_CLKS);
		}
    }
    else//(ramp.modulation_value == 0) //indicates the switching should stop
    {
        QCW_enable_Control = 0;
    }
    //grab the old modulation value so it can be used to detect start of ramp
    ramp.modulation_value_previous = ramp.modulation_value;    

}

void update_interrupter (uint8 ic, uint8 mode)  
{
    /* Check if PW = 0, this indicates that the interrupter should be shut off */
    if(interrupter[ic].pw == 0)
    {
        switch (ic)
        {
            case 0:
                interrupter1_control_Control = 0b00;  
                break;
            default:
                break;
        }        
        interrupter[ic].duty = 0;
    }
    else if(mode == 1)
    {   
        /* Octave Pitch Bend */
        if(interrupter[ic].pitch_bend_flag)
        {
            if(interrupter[ic].pitch_bend != 8192)
            {
                int pitchwheel;
                int newnn;
                float exponent;
                float new_prd;
                pitchwheel = interrupter[ic].pitch_bend - 8192;
                newnn = interrupter[ic].note_number[0] + (pitchwheel/682);
                if(newnn < 11)
                {
                    newnn = 11;
                }
                else if(newnn > 127)
                {
                    newnn = 127;
                }
                exponent = (float)pitchwheel/8192;
                exponent *= -1; //allows formula to work on period values instead of frequency values
                new_prd = exp2f(exponent)*(float)midi_note_period[interrupter[ic].note_number[0]];
                if(new_prd > 65535)
                {
                    new_prd = 65535;
                }
                interrupter[ic].prd = round(new_prd);
                interrupter[ic].pb_nn = newnn;
            }
            else
            {
                interrupter[ic].prd = midi_note_period[interrupter[ic].note_number[0]];
                interrupter[ic].pb_nn = interrupter[ic].note_number[0];
            }
            interrupter[ic].pitch_bend_flag = 0;
        }      
        
        /* Apply MIDI Volume / Aftertouch / Velocity Control */
        interrupter[ic].pw = midi_note_pw[interrupter[ic].pb_nn];
        if(config.midi_volume_control & 1)
        {
            interrupter[ic].pw = ((interrupter[ic].pw*interrupter[ic].volume)>>7)+1;
        }
        if(config.midi_aftertouch_control & 1)
        {
            interrupter[ic].pw = ((interrupter[ic].pw*interrupter[ic].aftertouch[0])>>7)+1;
        }
        if(config.midi_velocity_control & 1)
        {
            interrupter[ic].pw = ((interrupter[ic].pw*interrupter[ic].velocity[0])>>7)+1;
        }
        
        uint16 gain = 127;
        if(config.midi_volume_control & 2)
        {
            gain = ((gain*interrupter[ic].volume)>>7)+1;
        }
        if(config.midi_aftertouch_control & 2)
        {
            gain = ((gain*interrupter[ic].aftertouch[0])>>7)+1;
        }
        if(config.midi_velocity_control & 2)
        {
            gain = ((gain*interrupter[ic].velocity[0])>>7)+1;
        }
        if(gain > 127) gain = 127;
        ct1_dac_val[ic] = params.min_tr_cl_dac_val + ((gain*params.diff_tr_cl_dac_val)>>7);
    }
    
    /* Check the pulsewidth command */
    if(interrupter[ic].pw > config.max_tr_pw)
    {
        interrupter[ic].pw = config.max_tr_pw;
    }

    /* Check that the period is long enough to meet restrictions, if not, scale it */
    while(interrupter[ic].prd < min_tr_prd)
    {
        if(interrupter[ic].prd == 0) //signals a "one-shot" event
        {
            interrupter[ic].prd = 60000;
            /* Update Interrupter PWMs with new period/pw */
            CyGlobalIntDisable;
            switch(ic)
            {
                case 0:
                    int1_prd = interrupter[0].prd - 3;
                    int1_cmp = interrupter[0].prd - interrupter[0].pw - 3;
                    interrupter1_control_Control = 0b01;
                    interrupter1_control_Control = 0b00;
                    break;
                default:
                    break;
            } 
            CyGlobalIntEnable;
            /* Reset Watchdog */
            watchdog_reset_Control = 1;
            watchdog_reset_Control = 0;
            return;
        }
        else
        {
            interrupter[ic].prd = interrupter[ic].prd<<1;   //octave shift down
        }
    }
        
    /* Compute the duty cycle and mod the PW if required */
    uint16 total_duty;
    uint16 new_duty;
    uint8 i;
    interrupter[ic].duty = (interrupter[ic].pw*1000)/interrupter[ic].prd;  //gives duty cycle as 0.1% increment
    total_duty = interrupter[0].duty+interrupter[1].duty+interrupter[2].duty;
    if(total_duty > config.max_tr_duty)
    {
        for(i = 0; i < 2; i++)
        {
            new_duty = (config.max_tr_duty*interrupter[i].duty)/total_duty;
            interrupter[i].duty_limited_pw = new_duty*interrupter[i].prd/1000;
        }   
    }
    else
    {
        for(i = 0; i < 2; i++)
        {
            interrupter[i].duty_limited_pw = interrupter[i].pw;
        } 
    }
    
    /* Update interrupter registers */
    CyGlobalIntDisable;
    if(interrupter[0].pw != 0)
    {
        int1_prd = interrupter[0].prd - 3;
        int1_cmp = interrupter[0].prd - interrupter[0].duty_limited_pw - 3;
        if(interrupter1_control_Control == 0)
        {
            interrupter1_control_Control = 0b11;
            interrupter1_control_Control = 0b10;
        }                    
    }
    CyGlobalIntEnable;
    watchdog_reset_Control = 1;
    watchdog_reset_Control = 0; 
}


 

