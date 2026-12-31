/*TESLA GUN CODE!!!

Code designed on/for PSoC Creator V3.1

Tips for playing with the UD3 without an external controller:

Updating the configuration settings:
1) halt the code, load the "config" structure into the debugger window, modify settings as desired
2) run the code with new settings in place (so that they take hold)
3) halt the code, set sc = 1, this will run code that store the config structure to eeprom

Defeating the interrupter watchdog timeout (required for continued operation without MPTCC):
1) load variable "wd_kill" into debug window, set it to 1, this will keep the watchdog from killing the interrupters.
    Optionally, you can set wd_kill = 1 at the top of main.c and it will be disabled automatically

Getting it to drive pulses (non phase-shift mode):
1) set "run_pulse_test" to 1, this will trigger the update_interrupter routine which controls the interrupters
    optionally, you can set run_pulse_test = 1 at top of main.c and it will run automatically.
2) load the "interrupter[0]" structure into the debugger window
3) the only 2 variables in the structure that need to be set are ".prd" (period in uS) and ".pw" (in uS)
    ** setting .prd = 0 (and .pw != 0) will trigger a one-shot event for the interrupter, only useful when the debugger is hooked up.

Running test QCW pulses:
1) in "UD3config.h" near the top of the file, set "ext_trig_runs_CW        1" (make sure to undo this later!)
2) Set the "config.max_qcw_pw" to desired value (units are uS*10).
3) engaging the trigger/enable should fire a 10mS or so ramp that holds maximum voltage 
    until either the QCW pulse limiter stops it, or you let go of the switch. 


 * ========================================
*/
#include <device.h>
#include <math.h>
#include "UD3config.h"
#include "DMA.h"
#include "interrupter.h"
#include "ZCDtoPWM.h"
#include "UART1.h"
#include "myeeprom.h"
#include "analogs.h"
#include "charging.h"
#include "telemetry.h"
#include "thermistor.h"
#include "console.h"
//#include "autotune.h"

//test code variables
uint8 sc;
uint8 wd_kill = 0;          //set to 1 to disable watchdog
uint8 run_pulse_test = 0;   //set to 1 to make interrupter run continously in test mode
uint16 test_prd = 50000;    //set as desired, used for test mode
uint8 test_pw = 50;         //set as desired, used for test mode


void main()
{
    system_fault_Control = 0;   //this should suppress any start-up sparking until the system is ready
    EEPROM_Start();
	initialize_config();		//set up the default configuration structure
    get_configuration();    	//reads eeprom and fills out configuration structure
    config.SLR_Vbus = VBUS_BOOT_DEFAULT;    //always start low, higher has to be asked for over serial
    initialize_DMA();           //sets up all DMA channels
    initialize_interrupter();   //initializes hardware related to the interrupter
    initialize_ZCD_to_PWM();    //initializes hardware related to ZCD to PWM
    initialize_analogs();       //initializes all other analog hardware
    initialize_current();       //primary current measurement
    initialize_uart();         	//initializes the UART hardware
    initialize_thermistor();    //initializes the Thermistor inputs and handler
    initialize_charging();		//
    CyGlobalIntEnable;          //enables interrupts

    //calls that must always happen after updating the configuration/settings
    configure_ZCD_to_PWM(); 
    	
    if(auto_charge_bus)
    {
        bus_command = BUS_COMMAND_ON;
    }
	
	// Wait for precharge
	uint32 timeout = 0;
	while(
		auto_charge_bus && 
		telemetry.bus_status != BUS_READY && 
		timeout < 8000000)
	{
		timeout++;
	}
	
	// Zero out the current sensor
//	zero_current_sensor();
    rx_blink_Control = 1;    
    for(;;)
    {
        //UART control
        if(comm_mode == COMM_MODE_CONSOLE)
        {
            if(read_ptr != write_ptr) rx_blink_Control = 0;
            console_service();
            rx_blink_Control = 1;
        }
        else while((read_ptr != write_ptr) && (comm_mode == COMM_MODE_LEGACY))
        {
            rx_blink_Control = 0;
            handle_uart();
            rx_blink_Control = 1;
        }
        
        //UVLO feedback via system_fault (LED2)
        telemetry.uvlo_stat = UVLO_status_Status;
        if((bus_command == BUS_COMMAND_FAULT)||(telemetry.uvlo_stat == 0)||(telemetry.bus_status == BUS_CHARGING))
        {
            system_fault_Control = 0;
        }
        else
        {
            system_fault_Control = 1;
        }
                
        //for use with debugger: set sc = 1 to have the updated configuration stored to eeprom
        if(sc)
        {
            sc = 0;
            store_configuration();
            initialize_interrupter();
			initialize_charging();
            configure_ZCD_to_PWM(); 
        } 
        //for test use: set wd_kill = 1 to defeat the watchdog timeout
        if(wd_kill)
        {
            watchdog_reset_Control = 1;
            watchdog_reset_Control = 0;    
        }
        //for test use: will run interrupter
        if(run_pulse_test)
        {
            interrupter[0].prd = test_prd;
            interrupter[0].pw = test_pw;
            update_interrupter(0,0);
        }        
                
//        update_interrupter(0,0);      
        if(ext_trig_runs_CW)
        {
            uint32 i = 0;
            watchdog_reset_Control = 1;
            watchdog_reset_Control = 0;
            if((ramp.modulation_value < 127)&&(ramp.modulation_value > 0))
            {
                ramp.modulation_value++;
                ramp_control();
                while(i < 1000)
                {i++;}
            }
        }
    }
}

/* [] END OF FILE */
