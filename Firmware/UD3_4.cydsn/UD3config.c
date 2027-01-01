/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#include <device.h>
#include "UART1.h"
#include "myeeprom.h"
#include "UD3config.h" 


    
void initialize_config(void)
{   
    //test initialization!
	defconfig.max_tr_pw 			= 1000; //uSec
	defconfig.max_tr_prf 			= 800; //Hz
	defconfig.max_qcw_pw 			= 10000; //uSec
	defconfig.max_tr_current 		= 250; //Amps
	defconfig.max_qcw_current 		= 150; //amps
	defconfig.temp1_max				= 40; //*C
	defconfig.temp2_max			 	= 40; //*C
	defconfig.psb_start_val 		= 10; //15.625nS counts
	defconfig.ct1_ratio 			= 245; //N turns
	defconfig.ct2_ratio 			= 2000; //N turns
	defconfig.lead_time	 			= 500; //nSec
	defconfig.start_freq 			= 3762; //Hz*100
	defconfig.start_cycles 			= 6; //number of cycles
	defconfig.channel_id 			= 0;
	defconfig.max_tr_duty 			= 100;
	defconfig.max_qcw_duty 			= 350;    //max QCW duty cycle in 0.1% increment
	defconfig.temp1_setpoint 		= 30;
	defconfig.hf_glitch_detect 		= 0;
	defconfig.lf_glitch_detect 		= 0;
	defconfig.midi_volume_control 	= 0;
	defconfig.midi_aftertouch_control = 0;
	defconfig.midi_velocity_control = 0;
	defconfig.min_tr_current 		= 100;
	defconfig.ext_trig_enable 		= 0;
	defconfig.pb_reset 				= 1;
	defconfig.batt_lockout_v 		= 360;
	defconfig.ct2_burden 			= 500; //in deciOhms
	defconfig.ct1_burden 			= 33; //in deciOhms
	defconfig.SLR_Fswitch 			= 500;
	defconfig.SLR_Vbus				= VBUS_BOOT_DEFAULT;
	defconfig.PSscheme 				= 0;	//see charging.h for schemes
	defconfig.ramp_vmax 			= 45;
	defconfig.drive_delay 			= 290;	//measured 2026-12-27: lead_time 420 gave 130nS at the bridge
	defconfig.soft_current 			= 120;
	defconfig.pri_l 				= 100;
	defconfig.start_current 		= 0;
	defconfig.start_drive 			= 80;
	defconfig.start_rise 			= 30;
	defconfig.start_detect 			= 8;
	defconfig.start_timeout 		= 60;
	defconfig.start_miss 			= 0;
	defconfig.low_lead 				= 60;
	defconfig.min_on 				= 15;
	defconfig.comm_mode 			= COMM_MODE_DEFAULT;
	defconfig.min_freq 				= 0;	//off
	uint8 a;
	for(a = 0; a < NUM_ID_DATABYTE; a++)
	{
	ud_id.databyte[a] = 0;
	}
}



/* [] END OF FILE */
