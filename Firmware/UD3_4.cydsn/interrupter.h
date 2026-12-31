/*

The internal_interrupter enables the ZCDtoPWM hardware.  
Its a 16 bit PWM clocked at 1MHz, so thats 1uS per count.

*/
#ifndef INTERRUPTER_H
#define INTERRUPTER_H
#include <cytypes.h>
#define INTERRUPTER_CLK_FREQ        1000000
#define WATCH_DOG_PERIOD            225         //mS

/* DMA Configuration for int1_dma */
#define int1_dma_BYTES_PER_BURST 8
#define int1_dma_REQUEST_PER_BURST 1
#define int1_dma_SRC_BASE (CYDEV_SRAM_BASE)
#define int1_dma_DST_BASE (CYDEV_PERIPH_BASE)

typedef struct
{
    uint16 pw;
    uint16 duty_limited_pw;
    uint16 prd;
    uint16 duty;
    uint8 volume;
    uint16 pitch_bend;
    uint8 pitch_bend_flag;
    uint8 pb_nn;
    uint8 is_active[11];      //the 0th entry holds newest data, cells 1:10 hold the buffer
    uint8 note_number[11];
    uint8 note_on_number;
    uint8 velocity[11];
    uint8 note_on_velocity;
    uint8 aftertouch[11];
    uint8 aftertouch_nn;
    uint8 aftertouch_val;
    uint8 note_off_number;
    uint8 note_off_velocity;
}interrupter_params;

interrupter_params interrupter[2];

typedef struct
{
uint16 modulation_value;
uint16 modulation_value_previous;
uint16 shift_period;     //bridge on-time in PWM clocks
uint8 saturated;         //the ramp asks for more than the bus can give
uint8 hold;              //1 = the pulse has started but the ramp has not, hold_drive is the drive
uint16 hold_part;        //0 to 256: how much of hold_drive is on during the start
uint32 hold_drive;       //in counts of bus_filt. During the ramp: not lower than this until the ramp gets there, 0 = off
}ramp_params;

ramp_params ramp;

#define QCW_PERIOD_MAX      6553u       //ticks. Time since the last pulse counts up to here for the duty limit
void qcw_limiter_tick(void);

extern uint16 pw_override;

void initialize_interrupter (void);
void update_interrupter (uint8 ic, uint8 mode); 
void ramp_control(void);
void ramp_law_init(void);

#if (ADC_DelSig_CFG1_SRATE > 100000)
#define LIM_SUM         2u              //results per step of the controller
#else
#define LIM_SUM         1u
#endif

typedef struct
{
    float  counts;      //ADC counts per amp
    uint32 total;       //running total since boot: results in the top 8 bits, their sum below
    int32  peak;        //highest value the soft limit worked with in this pulse, LIM_SUM results
    uint32 limit;       //the most the soft limit allows, x32768. 32768 = not limiting
    uint32 drive_total; //running total of what the bridge was told, x32768 of what the bus can give, plus DRIVE_OFFSET.
                        //Count in the top 8 bits, sum below, like total
    uint8  lost;        //the bridge got half a cycle out of step and was switched off
    uint8  limited;     //the soft limit has been active in this pulse
}current_struct;
extern volatile current_struct current;

#define DRIVE_OFFSET    16384           //keeps the sum positive: the drive can be a little below zero

void initialize_current(void);
void current_limit_select(uint16 start);
void current_limit_start(void);
void current_limit_stop(void);

#endif
