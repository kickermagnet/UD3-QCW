/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#include <device.h>
#include <math.h>
#include "UD3config.h"
#include "UART1.h"
#include "interrupter.h"
#include "ZCDtoPWM.h"

void initialize_ZCD_to_PWM(void)
{
    //initialize all the timers/counters/PWMs
    PWMA_Start();
    PWMB_Start();
    FB_capture_Start();
    ZCD_counter_Start();
    FB_glitch_inhibit_Start();
#ifdef HAS_START_OSC
    START_OSC_Start();
#endif
    
    //initialize all comparators
    ZCD_compA_Start();
    ZCD_compB_Start();
    CT1_comp_Start();
    
    //initialize the DACs
    CT1_dac_Start();
    ZCDref_Start();

    //start the feedback filter block
    FB_Filter_Start();
    FB_Filter_SetCoherency(FB_Filter_CHANNEL_A, FB_Filter_KEY_MID);
//	FB_Filter_SetDalign(FB_Filter_STAGEA_DALIGN, FB_Filter_ENABLED);
//	FB_Filter_SetDalign(FB_Filter_HOLDA_DALIGN, FB_Filter_ENABLED);

    configure_ZCD_to_PWM();
}

/* The feedback filter averages the last four half periods. After a pulse these are the ones of a long spark, and the
   next pulse starts at a higher frequency. Fill it with start_freq again. The ones from the bridge only get in while a
   pulse is on */
void prime_feedback(void)
{
	uint8 z;
	for(z = 0; z < 4; z++)
	{
		FB_Filter_Write24(FB_Filter_CHANNEL_A, params.pwm_top - params.start_half);
		CyDelayUs(2);
	}
}

void configure_ZCD_to_PWM(void)
{
    //this function calculates the variables used at run-time for the ZCD to PWM hardware
    //it also initializes that hardware so its ready for interrupter control
    
    float max_tr_cl_dac_val_temp;
    float max_qcw_cl_dac_val_temp;
    float min_tr_cl_dac_val_temp;
    float lead_time_temp;
    float pwm_start_prd_temp;
    
    //figure out the CT setups
    max_tr_cl_dac_val_temp = (((float)config.max_tr_current/(float)config.ct1_ratio)*config.ct1_burden)/(DAC_VOLTS_PER_STEP*10);
    if(max_tr_cl_dac_val_temp > 255)
    {
        max_tr_cl_dac_val_temp = 255;
    }
    params.max_tr_cl_dac_val = round(max_tr_cl_dac_val_temp);
    max_qcw_cl_dac_val_temp = (((float)config.max_qcw_current/(float)config.ct1_ratio)*config.ct1_burden)/(DAC_VOLTS_PER_STEP*10);
    if(max_qcw_cl_dac_val_temp > 255)
    {
        max_qcw_cl_dac_val_temp = 255;
    }
    params.max_qcw_cl_dac_val = round(max_qcw_cl_dac_val_temp);
    min_tr_cl_dac_val_temp = (((float)config.min_tr_current/(float)config.ct1_ratio)*config.ct1_burden)/(DAC_VOLTS_PER_STEP*10);
    if(min_tr_cl_dac_val_temp > 255)
    {
        min_tr_cl_dac_val_temp = 255;
    }
    params.min_tr_cl_dac_val =  round(min_tr_cl_dac_val_temp);
    
    ct1_dac_val[0] = params.max_tr_cl_dac_val;
    ct1_dac_val[1] = params.max_tr_cl_dac_val;
    ct1_dac_val[2] = params.max_qcw_cl_dac_val;
    
    params.diff_tr_cl_dac_val = params.max_tr_cl_dac_val - params.min_tr_cl_dac_val;
    
    //DC CT full scale
    params.Idc_fs = (50*(float)config.ct2_ratio)/(config.ct2_burden*4096);
    
    //initialize the ZCD counter
	if(config.start_cycles == 0)
    {
        ZCD_counter_WritePeriod(1);
        ZCD_counter_WriteCompare(1);
    }
	else
	{
    	ZCD_counter_WritePeriod(config.start_cycles*2);
    	ZCD_counter_WriteCompare(4);
	}
    
    //calculate lead time
    lead_time_temp = (float)config.lead_time/CPU_CLK_PERIOD;
    params.lead_time = round(lead_time_temp);
    
    //calculate starting period
    pwm_start_prd_temp = CPU_CLK_FREQ/(config.start_freq*200); //why 200? well 2 because its half-periods, and 100 because frequency is in hz*100
	params.pwm_top = round(pwm_start_prd_temp*2);  //top value for FB capture and pwm generators to avoid ULF crap
    params.pwma_start_prd = params.pwm_top - params.lead_time;
	params.pwma_start_cmp = params.pwm_top - pwm_start_prd_temp + 4;	//untested, was just 4;
    params.pwma_run_prd = params.pwm_top - params.lead_time;
	params.start_half = round(pwm_start_prd_temp);
#ifdef HAS_START_OSC
	params.pwma_start_cmp = 0;              //PWMA stays quiet until there is feedback
	params.pwmb_start_prd = params.pwm_top; //PWMB shifts the phase from the first cycle
	params.pwmb_start_cmp = 4;              //the start of a pulse replaces this
	{
		uint16 osc = (params.start_half + 1)/2; //clocked at half the CPU clock
		START_OSC_WritePeriod((osc > 256) ? 255 : (osc - 1));
		START_OSC_WriteCompare(1);
	}
#else
	params.pwmb_start_prd = params.start_half;  //PWMB is the oscillator during start_cycles, with the bridge at full on-time
    params.pwmb_start_cmp = 4;
#endif
	params.pwmb_start_psb_val = config.min_on;
	//Set up FB_GLITCH PWM
    params.fb_glitch_cmp = pwm_start_prd_temp/4;  //set the lock out period to be 1/4 of a cycle long
    if(params.fb_glitch_cmp > 255)
    {
        params.fb_glitch_cmp = 255;
    }
    FB_glitch_inhibit_WritePeriod(255);
    FB_glitch_inhibit_WriteCompare1(255-params.fb_glitch_cmp);
    FB_glitch_inhibit_WriteCompare2(255-params.fb_glitch_cmp + 2);   

    //initialize PWM generator
    PWMA_WritePeriod(params.pwma_start_prd);
    PWMA_WriteCompare(params.pwma_start_cmp);
    
    //start up oscillator
    PWMB_WritePeriod(params.pwmb_start_prd);
    PWMB_WriteCompare(params.pwmb_start_cmp);
    //initialize FB Capture period to account for 10 count offset in timing due to reset delay.
    FB_capture_WritePeriod(params.pwm_top - 10);
    //i think that initializing these might fix a bug that QCW mode always seems to miss the first pulse when the UD3
    //is first started.
    ramp.modulation_value = 0;
    ramp.modulation_value_previous = 0;
    
	//prime the feedback filter with fake values so that the first time we use it, its not absolutely garbage
	uint8 z;
	for(z = 0; z < 5; z++)
	{
		FB_Filter_Write24(FB_Filter_CHANNEL_A,params.pwm_top - round(pwm_start_prd_temp));
		uint16 wait = 0;
		while(wait < 255)	wait++;
	}
	
	ramp_law_init();
	
	//set reference voltage for zero current detector comparators
    ZCDref_Data = 25;
	ZCDref_Data = 25;
}


/* [] END OF FILE */
