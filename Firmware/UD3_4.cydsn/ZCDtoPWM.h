/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#ifndef ZCDTOPWM_H
#define ZCDTOPWM_H
#include <cytypes.h>
#define CPU_CLK_PERIOD 15.6325
#define CPU_CLK_FREQ 64000000
#define DAC_VOLTS_PER_STEP 0.016
#define R_BURDEN 3.3

/* Delays in the hardware, in PWM clocks. Measured with a scope on 2026-12-31, 250 to 400V bus, 360 to 580kHz.
FB_capture stands still while it is being reset. Its period makes up for 10 clocks of that, but it is about 16, so
pwm_top - fb_filter_out is 6 clocks less than half a period. fb_filter_out itself also decides when the bridge switches,
and lead_time and drive_delay have been set with it the way it is, so it is only put right where the half period is used.
The bridge stays on 2.5 clocks longer than the on-time that PWMB is given. */
#define FB_LOST_CLKS        6u
#define BRIDGE_EXTRA_CLKS   2.5f

typedef struct
{
    uint8 max_tr_cl_dac_val;
    uint16 lead_time;
    uint16 pwma_start_prd;
	uint16 pwma_start_cmp;
	uint16 pwma_run_prd;
    uint16 pwmb_start_prd;
    uint16 pwmb_start_cmp;
    uint16 start_half;      //half a period of start_freq, PWM clocks
    uint16 pwm_top;
    uint16 fb_glitch_cmp;
    uint16 pwmb_psb_prd;
    uint16 pwmb_psb_val;
    uint16 pwmb_start_psb_val;  //shortest on-time
    uint8 max_qcw_cl_dac_val;
    uint16 min_tr_prd;
    uint8 min_tr_cl_dac_val;
    uint8 diff_tr_cl_dac_val;
    float Idc_fs;
} parameters;
volatile parameters params;

//variables read by DMA for PWM stuffs
uint16 pwma_init_val; //holds the initial PWMA compare2 value, DMA transfers it to the PWMA module
uint16 fb_filter_in;
uint16 fb_filter_out;
uint16 fb_fake;
uint8 ct1_dac_val[3];


//The start oscillator is PWMB, which can not shift the phase at the same time. With a PWM called START_OSC in the
//schematic (see CONSOLE.md) the pulse starts phase shifted. The code works with and without it
#ifdef CY_PWM_START_OSC_H
#define HAS_START_OSC
#endif

void initialize_ZCD_to_PWM(void);
void prime_feedback(void);
void configure_ZCD_to_PWM(void);

#endif

//[] END OF FILE
