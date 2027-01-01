/* Configuration File for UD3 (rough draft)
This file should hold all the user-configurable parameters for a UD3 board.
*/
#ifndef UD3CONFIG_H
#define UD3CONFIG_H
#include <cytypes.h>
#define fan_controller          1   //enables fan controller
#define auto_charge_bus         0   //enables auto charging of DC bus on start up (no wait for command)
#define auto_charge_battery     0
//serial port. Set comm_mode from the console (then "save") to change it without a reflash
#define COMM_MODE_CONSOLE       1   //ASCII console at CONSOLE_BAUD
#define COMM_MODE_LEGACY        2   //binary protocol for the control box, at the rate set by Clock_16 in the schematic
#define COMM_MODE_DEFAULT       COMM_MODE_CONSOLE   //used until comm_mode has been saved
#define CONSOLE_BAUD            115200  //parity is fixed to EVEN in the UART component, for both modes
#define UART_SOURCE_CLK_HZ      64000000    //MASTER_CLK, feeds Clock_16
#define UART_OVERSAMPLE         8

//SLR charger setpoint
#define VBUS_BOOT_DEFAULT       50  //V, never read from eeprom
#define VBUS_SET_MIN            20
#define VBUS_SET_MAX            400
#define VBUS_BOOTLOAD_MAX       60  //above this a firmware update is refused

#define MIN_FREQ_MAX            10000   //Hz*100, highest min_freq

#define ext_trig_runs_CW        0   //special test mode where holding the trigger runs the coil in CW mode

//the structure for the user-controlled configuration
typedef struct 
{
    uint16 max_tr_pw;       //uSec
                            //maximum allowed pulsewidth in transient mode
    uint16 max_tr_prf;      //Hz
                            //maximum allowed pulse repetition frequency in transient mode
    uint16 max_qcw_pw;      //uSec*10
                            //maximum allowed pulse duration in QCW mode.  
    uint16 max_tr_current; //Amps
                            //maximum allowed limit setting for CT1 (primary) input
    uint16 max_ct2_current; //milliAmps
                            //maximum allowed limit setting for CT2 (secondary) input
    uint16 max_i2t;         //amp^2*t
                            //maximum I^2*t value, used as a pulsewidth limiter
    uint16 max_qcw_current; //amps
                            //current limiter setting for QCW mode
    uint8 temp1_max;        //*C
                            //disables drive above this temp
    uint8 temp2_max;        //*C
                            //disables drive above this temp
    uint8 psb_start_val;	//15.625nS counts
                            //disables drive above this temp
    uint16 ct1_ratio;       //N turns
                            //used for calculating current limit settings
    uint16 ct2_ratio;       //N turns
                            //used for calculating current limit settings
    uint16 lead_time;       //nSec
                            //desired switching timing 
    uint16 start_freq;      //Hz*100
                            //used for starting frequency
    uint8 start_cycles;     //number of cycles at start_freq. 0 = half a cycle
                            //used for starting frequency
    uint8 channel_id;       //used for filtering UART data when multiple UDs are in use
    uint16 max_tr_duty;     //max transient mode duty cycle in 0.1% increment
    uint16 max_qcw_duty;    //max QCW duty cycle in 0.1% increment
    uint8 temp1_setpoint;
    uint8 hf_glitch_detect;
    uint8 lf_glitch_detect;
    uint8 midi_volume_control;
    uint8 midi_aftertouch_control;
    uint8 midi_velocity_control;
    uint8 min_tr_current;
    uint8 ext_trig_enable;
    uint8 pb_reset;         //if set, pitch bend will be reset on each new midi note event
    uint16 batt_lockout_v;  //in volts
    uint16 ct2_burden;      //in deciOhms
    uint16 ct1_burden;      //in deciOhms
	uint16 SLR_Fswitch;		//in 0.1khz increment
	uint16 SLR_Vbus;		//in Volts
	uint8 PSscheme;			//used to select how the pre-charge/battery lockout etc function
	uint16 ramp_vmax;		//in Volts, 100% on a ramp is the drive a bus of this voltage gives at full on-time
	uint16 drive_delay;		//nSec, from the comparators to the bridge output. lead_time minus this is the real lead
	uint16 soft_current;	//amps, the phase shift holds the primary current here. Set above max_qcw_current = off
	uint16 pri_l;			//x0.1uH, primary inductance, sets how hard the soft limit reacts
	uint16 start_current;	//amps, reached at the start of a pulse while waiting for a spark. 0 = the pulse starts with the ramp
	uint16 start_drive;		//in Volts, highest drive during the start
	uint8 start_rise;		//x0.1mS, time from half of start_current to all of it
	uint8 start_detect;		//in Volts, extra drive that counts as a spark
	uint16 start_timeout;	//x0.1mS
	uint8 start_miss;		//no spark by then: 0 = end the pulse, 1 = start the ramp anyway
	uint8 low_lead;			//nSec, extra lead that very low drives may use
	uint8 min_on;			//15.625nS counts, shortest on-time of the bridge
	uint8 comm_mode;		//serial protocol to start up with, see COMM_MODE_xxx
	uint16 min_freq;		//Hz*100, a QCW ramp ends when the bridge runs slower than this. 0 = off
} ud3cfg;
ud3cfg config, defconfig;
    
void initialize_config(void);

#endif


/* [] END OF FILE */
