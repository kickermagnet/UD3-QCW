/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */

#include <device.h>
#include <math.h>
#include "analogs.h"
#include "UART1.h"
#include "telemetry.h"
#include "charging.h"
#include "UD3config.h"
#include "myeeprom.h"


uint32 low_battery_counter;
uint8 charger_pwm;
int16 initial_vbus, final_vbus, delta_vbus;
uint32 charging_counter;

void initialize_charging (void)
{
    telemetry.bus_status = BUS_OFF;
	if((config.PSscheme == BAT_BOOST_BUS_SCHEME)||(config.PSscheme == AC_OR_BATBOOST_SCHEME))
	{
		SLR_Control = 0;
		SLRPWM_Start();
		if(config.SLR_Fswitch == 0)
		{
			config.SLR_Fswitch = 500;	//just in case it wasnt ever programmed
			store_setting(SET_SLR_FSWITCH, config.SLR_Fswitch);
		}
		uint16 x;
		x = (320000/config.SLR_Fswitch); 
		if((x%2) != 0)	x++;	//we want x to be even
		SLRPWM_WritePeriod(x+1);
		SLRPWM_WriteCompare(x>>1);
	}
	initial_vbus = 0;
	final_vbus = 0;
	charging_counter = 0;
}

void control_precharge (void)
{	//this gets called from analogs.c when the ADC data set is ready, 8khz rep rate
    uint32 v_threshold;
    uint16 hysteresis;
    
    if(bus_command == BUS_COMMAND_ON)
    {
		if(config.PSscheme == BAT_PRECHARGE_BUS_SCHEME)
		{
        	v_threshold = (float)telemetry.batt_v*0.95;
        	if(telemetry.batt_v >= (config.batt_lockout_v-1))
        	{
            	if(telemetry.bus_v >= v_threshold)
            	{
                	relay_Write(RELAY_ON);
                	telemetry.bus_status = BUS_READY;
            	}
            	else if(telemetry.bus_status != BUS_READY)
           	 	{
                	telemetry.bus_status = BUS_CHARGING;
                	relay_Write(RELAY_CHARGE);
            	}
            	low_battery_counter = 0;
        	}
        	else
        	{
            	low_battery_counter++;
            	if(low_battery_counter > LOW_BATTERY_TIMEOUT)
            	{
                	relay_Write(RELAY_OFF);
	                telemetry.bus_status = BUS_BATT_UV_FLT;
	                bus_fault = BUS_BATT_UV_FLT;
    	            bus_command = BUS_COMMAND_FAULT;
        	    }      
        	}
		}
		
		else if(config.PSscheme == BAT_BOOST_BUS_SCHEME)
		{
			//4%, at least 2V. A wide band lets some pulses start with a full bus and others with a drained one
			hysteresis = config.SLR_Vbus/25;
			if(hysteresis < 2) hysteresis = 2;
			if(telemetry.bus_v < (config.SLR_Vbus - hysteresis))
			{
				SLR_Control = 1;
				telemetry.bus_status = BUS_READY;	//its OK to operate the TC when charging from SLR
			}
			else if(telemetry.bus_v > config.SLR_Vbus)
			{
				SLR_Control = 0;
				telemetry.bus_status = BUS_READY;
			}
			else if(telemetry.bus_status == BUS_OFF)
			{
				telemetry.bus_status = BUS_READY;	//already in range when the bus was switched on
			}
			
			if(telemetry.batt_v >= (config.batt_lockout_v-1))
        	{
				low_battery_counter = 0;
			}
			else
        	{
            	low_battery_counter++;
            	if(low_battery_counter > LOW_BATTERY_TIMEOUT)
            	{
                	SLR_Control = 0;
	                telemetry.bus_status = BUS_BATT_UV_FLT;
	                bus_fault = BUS_BATT_UV_FLT;
    	            bus_command = BUS_COMMAND_FAULT;
        	    }      
        	}
		}
		
		else if(config.PSscheme == AC_PRECHARGE_BUS_SCHEME)
		{
			//we cant know the AC line voltage so we will watch the bus voltage climb and infer when its charged by it not increasing fast enough
			//this logic is part of a charging counter
			if(charging_counter == 0)	initial_vbus = telemetry.bus_v;
			charging_counter++;
			if(charging_counter > AC_PRECHARGE_TIMEOUT)
			{
				final_vbus = telemetry.bus_v;
				delta_vbus = final_vbus - initial_vbus;
				if((delta_vbus < 4)&&(telemetry.bus_v > 250))
				{
					relay_Write(RELAY_ON);
                	telemetry.bus_status = BUS_READY;
				}
				else if(telemetry.bus_status != BUS_READY)
				{
					relay_Write(RELAY_CHARGE);
					telemetry.bus_status = BUS_CHARGING;
				}
				charging_counter = 0;
			}
		}
		
		else if(config.PSscheme == AC_OR_BATBOOST_SCHEME)
		{
			//this routine determines if the battery or the AC line should be used
			//first, assume there is mains voltage
			relay_Write(RELAY_CHARGE);
			telemetry.bus_status = BUS_CHARGING;
			//test if this is true by watching the bus voltage increase
			if(charging_counter == 0)	initial_vbus = telemetry.bus_v;
			charging_counter++;
			if(charging_counter > CHARGE_TEST_TIMEOUT)	
			{
				final_vbus = telemetry.bus_v;
				delta_vbus = final_vbus - initial_vbus;
				if(delta_vbus > 4)	config.PSscheme = AC_PRECHARGE_BUS_SCHEME;
				//if this fails, check, is there battery voltage?
				else if(telemetry.batt_v >= (config.batt_lockout_v-1))	
				{
					config.PSscheme = BAT_BOOST_BUS_SCHEME;
					relay_Write(RELAY_OFF);
				}
				else
				{
					bus_command = BUS_COMMAND_FAULT;
					bus_fault = BUS_BATT_UV_FLT;
				}
				charging_counter = 0;
			}
		}
    }
    else
    {
        relay_Write(RELAY_OFF);
		SLR_Control = 0;
		telemetry.bus_status = BUS_OFF;
    }
}



/* [] END OF FILE */
