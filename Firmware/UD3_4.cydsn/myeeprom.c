/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */

#include <device.h>
#include "UD3config.h"
#include "UART1.h"
#include "myeeprom.h"

uint16 eeindex;
reg8 * regpointer;

void store_id(void)
{
    CySetTemp();
    regpointer = (reg8 *)CYDEV_EE_BASE;
    for(eeindex = 0; eeindex < NUM_ID_DATABYTE; eeindex++)
    {
         EEPROM_ByteWrite(ud_id.databyte[eeindex], 127, eeindex);
    }
}

void store_setting(uint8 setting_id, uint32 setting_data)
{
    CySetTemp();
    regpointer = (reg8 *)CYDEV_EE_BASE;
    EEPROM_ByteWrite(setting_data, setting_id, 0);
    EEPROM_ByteWrite(setting_data>>8, setting_id, 1);
    EEPROM_ByteWrite(setting_data>>16, setting_id, 2);
    EEPROM_ByteWrite(setting_data>>24, setting_id, 3);
}

void get_configuration(void)
{
    regpointer = (reg8 *)CYDEV_EE_BASE;
    
    config.max_tr_pw = regpointer[SET_MAX_TR_PW<<4];
    config.max_tr_pw |= regpointer[(SET_MAX_TR_PW<<4)+1]<<8;
	if(config.max_tr_pw == 0)	config.max_tr_pw	= defconfig.max_tr_pw;

    config.max_tr_prf = regpointer[SET_MAX_TR_PRF<<4];
    config.max_tr_prf |= regpointer[(SET_MAX_TR_PRF<<4)+1]<<8;
	if(config.max_tr_prf == 0)	config.max_tr_prf	= defconfig.max_tr_prf;
	
    config.max_qcw_pw = regpointer[SET_MAX_QCW_PW<<4];
    config.max_qcw_pw |= regpointer[(SET_MAX_QCW_PW<<4)+1]<<8;
	if(config.max_qcw_pw == 0)	config.max_qcw_pw	= defconfig.max_qcw_pw;
	
    config.max_tr_current = regpointer[SET_MAX_TR_CURRENT<<4];
    config.max_tr_current |= regpointer[(SET_MAX_TR_CURRENT<<4)+1]<<8;
	if(config.max_tr_current == 0)	config.max_tr_current	= defconfig.max_tr_current;
	
    config.max_ct2_current = regpointer[SET_MAX_CT2_CURRENT<<4];
    config.max_ct2_current |= regpointer[(SET_MAX_CT2_CURRENT<<4)+1]<<8;
	if(config.max_ct2_current == 0)	config.max_ct2_current	= defconfig.max_ct2_current;
	
    config.max_i2t = regpointer[SET_MAX_I2T<<4];
    config.max_i2t |= regpointer[(SET_MAX_I2T<<4)+1]<<8;
//	if(config.max_i2t == 0)	config.max_i2t	= defconfig.max_i2t;
	
    config.max_qcw_current = regpointer[SET_MAX_QCW_CURRENT<<4];
    config.max_qcw_current |= regpointer[(SET_MAX_QCW_CURRENT<<4)+1]<<8;
	if(config.max_qcw_current == 0)	config.max_qcw_current	= defconfig.max_qcw_current;
	
    config.temp1_max = regpointer[SET_TEMP1_MAX<<4];
	if(config.temp1_max == 0)	config.temp1_max	= defconfig.temp1_max;
	
    config.temp2_max = regpointer[SET_TEMP2_MAX<<4];
	if(config.temp2_max == 0)	config.temp2_max	= defconfig.temp2_max;
	
    config.ct1_ratio = regpointer[SET_CT1_RATIO<<4];
    config.ct1_ratio |= regpointer[(SET_CT1_RATIO<<4)+1]<<8;
	if(config.ct1_ratio == 0)	config.ct1_ratio	= defconfig.ct1_ratio;
	
    config.ct2_ratio = regpointer[SET_CT2_RATIO<<4];
    config.ct2_ratio |= regpointer[(SET_CT2_RATIO<<4)+1]<<8;
	if(config.ct2_ratio == 0)	config.ct2_ratio	= defconfig.ct2_ratio;
    
	config.lead_time = regpointer[SET_LEAD_TIME<<4];
    config.lead_time |= regpointer[(SET_LEAD_TIME<<4)+1]<<8;
	if(config.lead_time == 0)	config.lead_time	= defconfig.lead_time;
	
    config.start_freq = regpointer[SET_RES_FREQ<<4];
    config.start_freq |= regpointer[(SET_RES_FREQ<<4)+1]<<8;
	const uint8 blank = (config.start_freq == 0);		//start_cycles is allowed to be 0, so that alone doesn't mean an empty eeprom
	if(config.start_freq == 0)	config.start_freq	= defconfig.start_freq;
	
    config.start_cycles = regpointer[SET_LOCK_CYCLES<<4];
	if(blank)	config.start_cycles	= defconfig.start_cycles;
	
//    config.channel_id = regpointer[SET_CHANNEL_ID<<4];

    config.psb_start_val = regpointer[SET_PSB_START_VAL<<4];
    if(config.psb_start_val == 0)	config.psb_start_val	= defconfig.psb_start_val;
	
    config.max_tr_duty = regpointer[SET_MAX_TR_DUTY<<4];
    config.max_tr_duty |= regpointer[(SET_MAX_TR_DUTY<<4)+1]<<8;
	if(config.max_tr_duty == 0)	config.max_tr_duty	= defconfig.max_tr_duty;
	
    config.max_qcw_duty = regpointer[SET_MAX_QCW_DUTY<<4];
    config.max_qcw_duty |= regpointer[(SET_MAX_QCW_DUTY<<4)+1]<<8;
	if(config.max_qcw_duty == 0)	config.max_qcw_duty	= defconfig.max_qcw_duty;
	
    config.temp1_setpoint = regpointer[SET_TEMP1_SETPOINT<<4];
	if(config.temp1_setpoint == 0)	config.temp1_setpoint	= defconfig.temp1_setpoint;
	
    config.hf_glitch_detect = regpointer[SET_HF_GLITCH_DETECT<<4];
//	if(config.hf_glitch_detect == 0)	config.hf_glitch_detect	= defconfig.hf_glitch_detect;
	
    config.lf_glitch_detect = regpointer[SET_LF_GLITCH_DETECT<<4];
//	if(config.lf_glitch_detect == 0)	config.lf_glitch_detect	= defconfig.lf_glitch_detect;    
    
	config.min_tr_current = regpointer[SET_MIN_TR_CURRENT<<4];
	if(config.min_tr_current == 0)	config.min_tr_current	= defconfig.min_tr_current;
	
    config.ext_trig_enable = regpointer[SET_EXT_TRIG_ENABLE<<4];
//	if(config.ext_trig_enable == 0)	config.ext_trig_enable	= defconfig.ext_trig_enable;
	
    config.batt_lockout_v = regpointer[SET_BATT_LOCKOUT_V<<4];
    config.batt_lockout_v |= regpointer[(SET_BATT_LOCKOUT_V<<4)+1]<<8;
//	if(config.batt_lockout_v == 0)	config.batt_lockout_v	= defconfig.batt_lockout_v;
	
    config.ct2_burden = regpointer[SET_CT2_BURDEN<<4];
    config.ct2_burden |= regpointer[(SET_CT2_BURDEN<<4)+1]<<8;
	if(config.ct2_burden == 0)	config.ct2_burden	= defconfig.ct2_burden;    
    
	config.ct1_burden = regpointer[SET_CT1_BURDEN<<4];
    config.ct1_burden |= regpointer[(SET_CT1_BURDEN<<4)+1]<<8;
	if(config.ct1_burden == 0)	config.ct1_burden	= defconfig.ct1_burden;
	
	config.SLR_Fswitch = regpointer[SET_SLR_FSWITCH<<4];
	config.SLR_Fswitch |= regpointer[(SET_SLR_FSWITCH<<4)+1]<<8;
	if(config.SLR_Fswitch == 0)	config.SLR_Fswitch	= defconfig.SLR_Fswitch;
	
	//SLR_Vbus is not read back on purpose: it starts at VBUS_BOOT_DEFAULT (see main.c) and this
	//function also runs after every settings change, which must not move the bus voltage
	
	config.PSscheme = regpointer[SET_PSSCHEME<<4];
//	if(config.PSscheme == 0)	config.PSscheme	= defconfig.PSscheme;

	config.ramp_vmax = regpointer[SET_RAMP_VMAX<<4];
	config.ramp_vmax |= regpointer[(SET_RAMP_VMAX<<4)+1]<<8;
	if(config.ramp_vmax == 0)	config.ramp_vmax	= defconfig.ramp_vmax;
	
	config.drive_delay = regpointer[SET_DRIVE_DELAY<<4];
	config.drive_delay |= regpointer[(SET_DRIVE_DELAY<<4)+1]<<8;
	if(config.drive_delay == 0)	config.drive_delay	= defconfig.drive_delay;
	
	config.soft_current = regpointer[SET_SOFT_CURRENT<<4];
	config.soft_current |= regpointer[(SET_SOFT_CURRENT<<4)+1]<<8;
	if(config.soft_current == 0)	config.soft_current	= defconfig.soft_current;
	
	config.pri_l = regpointer[SET_PRI_L<<4];
	config.pri_l |= regpointer[(SET_PRI_L<<4)+1]<<8;
	if(config.pri_l == 0)	config.pri_l	= defconfig.pri_l;
	
	config.start_current = regpointer[SET_START_CURRENT<<4];
	config.start_current |= regpointer[(SET_START_CURRENT<<4)+1]<<8;

	config.start_drive = regpointer[SET_START_DRIVE<<4];
	config.start_drive |= regpointer[(SET_START_DRIVE<<4)+1]<<8;
	if(config.start_drive == 0)	config.start_drive	= defconfig.start_drive;

	config.start_rise = regpointer[SET_START_RISE<<4];
	if(config.start_rise == 0)	config.start_rise	= defconfig.start_rise;

	config.start_detect = regpointer[SET_START_DETECT<<4];
	if(config.start_detect == 0)	config.start_detect	= defconfig.start_detect;

	config.start_timeout = regpointer[SET_START_TIMEOUT<<4];
	config.start_timeout |= regpointer[(SET_START_TIMEOUT<<4)+1]<<8;
	if(config.start_timeout == 0)	config.start_timeout	= defconfig.start_timeout;

	config.start_miss = regpointer[SET_START_MISS<<4];

	config.low_lead = regpointer[SET_LOW_LEAD<<4];
	if(config.low_lead == 0)	config.low_lead	= defconfig.low_lead;
	
	config.min_on = regpointer[SET_MIN_ON<<4];
	if(config.min_on == 0)	config.min_on	= defconfig.min_on;
	
	config.comm_mode = regpointer[SET_COMM_MODE<<4];
	if((config.comm_mode != COMM_MODE_CONSOLE)&&(config.comm_mode != COMM_MODE_LEGACY))	config.comm_mode = defconfig.comm_mode;
	
	config.min_freq = regpointer[SET_MIN_FREQ<<4];
	config.min_freq |= regpointer[(SET_MIN_FREQ<<4)+1]<<8;
	if(config.min_freq > MIN_FREQ_MAX)	config.min_freq	= defconfig.min_freq;	//never written. 0 is a valid setting: off
	
    //now get the stored ID
    uint16 regindex;
    for(eeindex = 0; eeindex < NUM_ID_DATABYTE; eeindex++)
    {
        regindex = eeindex + CYDEV_EEPROM_ROW_SIZE*ID_ROW;
        ud_id.databyte[eeindex] = regpointer[regindex];
    }
//    CyGlobalIntEnable;
}

void store_configuration(void)
{
    store_setting(SET_MAX_TR_PW, config.max_tr_pw);
    store_setting(SET_MAX_TR_PRF, config.max_tr_prf);
    store_setting(SET_MAX_QCW_PW, config.max_qcw_pw);
    store_setting(SET_MAX_QCW_CURRENT, config.max_qcw_current);
    store_setting(SET_MAX_TR_CURRENT, config.max_tr_current);
    store_setting(SET_MAX_CT2_CURRENT, config.max_ct2_current);
    store_setting(SET_MAX_I2T, config.max_i2t);
    store_setting(SET_TEMP1_MAX, config.temp1_max);
    store_setting(SET_TEMP2_MAX, config.temp2_max);
    store_setting(SET_CT1_RATIO, config.ct1_ratio);
    store_setting(SET_CT2_RATIO, config.ct2_ratio);
    store_setting(SET_LEAD_TIME, config.lead_time);
    store_setting(SET_RES_FREQ, config.start_freq);
    store_setting(SET_LOCK_CYCLES, config.start_cycles);
    store_setting(SET_PSB_START_VAL, config.psb_start_val);
    store_setting(SET_MAX_TR_DUTY, config.max_tr_duty);
    store_setting(SET_MAX_QCW_DUTY, config.max_qcw_duty);
    store_setting(SET_TEMP1_SETPOINT, config.temp1_setpoint);
    store_setting(SET_HF_GLITCH_DETECT, config.hf_glitch_detect);
    store_setting(SET_LF_GLITCH_DETECT, config.lf_glitch_detect); 
    store_setting(SET_MIN_TR_CURRENT, config.min_tr_current); 
    store_setting(SET_EXT_TRIG_ENABLE, config.ext_trig_enable);
    store_setting(SET_BATT_LOCKOUT_V, config.batt_lockout_v);
    store_setting(SET_CT2_BURDEN, config.ct2_burden);
    store_setting(SET_CT1_BURDEN, config.ct1_burden);
	store_setting(SET_SLR_FSWITCH, config.SLR_Fswitch);
	store_setting(SET_PSSCHEME, config.PSscheme);
	store_setting(SET_RAMP_VMAX, config.ramp_vmax);
	store_setting(SET_DRIVE_DELAY, config.drive_delay);
	store_setting(SET_SOFT_CURRENT, config.soft_current);
	store_setting(SET_PRI_L, config.pri_l);
	store_setting(SET_START_CURRENT, config.start_current);
	store_setting(SET_START_DRIVE, config.start_drive);
	store_setting(SET_START_RISE, config.start_rise);
	store_setting(SET_START_DETECT, config.start_detect);
	store_setting(SET_START_TIMEOUT, config.start_timeout);
	store_setting(SET_START_MISS, config.start_miss);
	store_setting(SET_LOW_LEAD, config.low_lead);
	store_setting(SET_MIN_ON, config.min_on);
	store_setting(SET_COMM_MODE, config.comm_mode);
	store_setting(SET_MIN_FREQ, config.min_freq);
}


/* [] END OF FILE */
