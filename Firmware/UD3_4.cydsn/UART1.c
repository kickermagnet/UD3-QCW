/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#include <device.h>
#include <math.h>
#include "interrupter.h"
#include "UART1.h"
#include "ZCDtoPWM.h"
#include "myeeprom.h"
#include "UD3config.h" 
#include "telemetry.h"
#include "charging.h"
#include "midi_periods.h"
#include "console.h"
#include "qcw.h"

volatile uint8 write_ptr = 0;
volatile uint8 read_ptr = 0;
volatile uint8 comm_mode = COMM_MODE_LEGACY;
static uint16 legacy_divider;   //Clock_16 setting from the schematic
uint8 buffer[256];

uint8 temp_data;
uint8 command;
uint8 command_type;
uint8 setting_type;
uint8 byte_counter;
uint8 telemetry_id;
uint8 uart_status;
uint8 parity_error_counter;
uint8 overrun_counter;
uint8 uart_error_counter;

// Get the high bits of a 14-bit number
uint8_t HIGH_BITS14(uint16_t word) 
{ 
	return (uint8_t)((word >> 7) & 0x7F); 
}

// Get the low bits of a word.
uint8_t LOW_BITS14(uint16_t word) 
{ 
	return (uint8_t)(word & 0x007F); 
}

// Get the high bits of a 14-bit number
uint8_t HIGH_BITS21(uint32_t word) 
{ 
	return (uint8_t)((word >> 14) & 0x7F); 
}

CY_ISR(UART1_interrupt_ISR)
{
    if(comm_mode == COMM_MODE_CONSOLE)
    {
        uint8 rx_status = UART_1_RXSTATUS_REG;  //has to be read before the data
        console_rx_isr(rx_status, UART_1_ReadRxData());
        return;
    }
    /* fetch new data from UART buffer */
    buffer[write_ptr] = UART_1_ReadRxData(); 
    write_ptr++;
	//added more code to catch uart RX "pile up" problem.
//	while(UART_1_ReadRxStatus()&UART_1_RX_STS_FIFO_NOTEMPTY)
//	{
//		buffer[write_ptr] = UART_1_ReadRxData();
//		write_ptr++;
//	}
}

void handle_uart (void)
{
    //this handles getting the new data and calling routines to use this data

    temp_data = buffer[read_ptr];   
    read_ptr++;
    if(temp_data&COMMAND_MASK)
    {
        if(temp_data == (COMMAND_QCW|config.channel_id))
        {
            command = COMMAND_QCW;
        }
        else if(temp_data == (COMMAND_TR1|config.channel_id))
        {
            command = COMMAND_TR1;
        }
        else if(temp_data == (COMMAND_TR2|config.channel_id))
        {
            command = COMMAND_TR2;
        }
        else if(temp_data == COMMAND_ONE_SHOT)
        {
            command = COMMAND_ONE_SHOT;
        }
        else if(temp_data == (COMMAND_GENERAL|config.channel_id))
        {
            command = COMMAND_GENERAL;
        }        
        else if(temp_data == COMMAND_STOP)
        {
            command = COMMAND_STOP;
            interrupter1_control_Control = 0;
            QCW_enable_Control = 0;
        }
        else if(temp_data == COMMAND_KEEPALIVE)
        {
            watchdog_reset_Control = 1;
            watchdog_reset_Control = 0;
			
			transmit_telemetry();
        }
        else
        {
            command = COMMAND_NULL;
        }
        byte_counter = 0;
    }
    
    else if(command == COMMAND_QCW)
    {
        if(byte_counter < (NUM_QCW_DATABYTE-1))
        {
            qcw_ctrl.databyte[byte_counter] = temp_data;
            byte_counter++;
        }
        else if(byte_counter == (NUM_QCW_DATABYTE-1))
        {
            qcw_ctrl.databyte[byte_counter] = temp_data;
            //this is a filter for the QCW data, it does a good job at filtering out a lot of bogus events, i think its RFI.
            if(qcw_ctrl.databyte[1] > 1) 
            {
                qcw_ctrl.glitch_counter++;
            }
            else    //good data, we think!
            {
                ramp.modulation_value = qcw_ctrl.databyte[0]|(qcw_ctrl.databyte[1]<<7);
                ramp_control();
            }    
            byte_counter = 0;
            command = COMMAND_NULL;
        }
        else
        {
            command = COMMAND_NULL;
        }
    }
    else if(command == COMMAND_TR1)
    {
        if(byte_counter < (NUM_TR_DATABYTE-1))
        {
            tr1_ctrl.databyte[byte_counter] = temp_data;
            byte_counter++;
        }
        else if(byte_counter == (NUM_TR_DATABYTE-1))
        {
            tr1_ctrl.databyte[byte_counter] = temp_data;
            interrupter[0].pw = tr1_ctrl.databyte[3]|(tr1_ctrl.databyte[4]<<7);
            interrupter[0].prd = (tr1_ctrl.databyte[0])|(tr1_ctrl.databyte[1]<<7)|(tr1_ctrl.databyte[2]<<14);            
            update_interrupter(0,0);
            byte_counter = 0;
            command = COMMAND_NULL;
        }
        else
        {
            command = COMMAND_NULL;
        }
    }
    else if(command == COMMAND_TR2)
    {
        if(byte_counter < (NUM_TR_DATABYTE-1))
        {
            tr2_ctrl.databyte[byte_counter] = temp_data;
            byte_counter++;
        }
        else if(byte_counter == (NUM_TR_DATABYTE-1))
        {
            tr2_ctrl.databyte[byte_counter] = temp_data;          
            interrupter[1].pw = tr2_ctrl.databyte[3]|(tr2_ctrl.databyte[4]<<7);
            interrupter[1].prd = (tr2_ctrl.databyte[0])|(tr2_ctrl.databyte[1]<<7)|(tr2_ctrl.databyte[2]<<14);
            update_interrupter(1,0);
            byte_counter = 0;
            command = COMMAND_NULL;            
        }
        else
        {
            command = COMMAND_NULL;
        }
    }
    else if(command == COMMAND_ONE_SHOT)
    {
        if(byte_counter < (NUM_OS_DATABYTE - 1))
        {
            one_shot.databyte[byte_counter] = temp_data;
            byte_counter++;
        }
        else if(byte_counter == (NUM_OS_DATABYTE - 1))
        {
            config.midi_volume_control = 2;
            one_shot.databyte[byte_counter] = temp_data;
            interrupter[0].pw = one_shot.databyte[0]|(one_shot.databyte[1]<<7);
            interrupter[0].prd = 0;
            interrupter[0].volume = one_shot.databyte[2];
            update_interrupter(0,0);
            byte_counter = 0;
            command = COMMAND_NULL;
        }
        else
        {
            command = COMMAND_NULL;
        }
    }
    else if(command == COMMAND_GENERAL)
    {
        if(byte_counter == 0)
        {
            command_type = temp_data;
            settings.databyte[byte_counter] = command_type;
            byte_counter++;        
            if(command_type == GENERAL_READID)
            {
                UART_1_PutChar(config.channel_id);
                transmit_id();  
                byte_counter = 0;
                command = COMMAND_NULL;
            }
            else if(command_type == GENERAL_RESET)
            {
//this routine kept accidentally getting called somehow when using my controller, it needs to be harder to access
                UART_1_PutChar(0);  
                /*
                initialize_config();
                store_configuration();
                store_id();
                configure_ZCD_to_PWM(); 
                initialize_interrupter();
                byte_counter = 0;
                command = COMMAND_NULL;                
                */
            }
        }
        else if(command_type == GENERAL_READSET)
        {
            if(byte_counter == 1)
            {
                //byte_counter = 1, this databyte holds the setting ID
                settings.databyte[byte_counter] = temp_data;
                setting_type = settings.databyte[byte_counter];
                transmit_setting();
                byte_counter = 0;
                command = COMMAND_NULL;
            }
        }
        else if(command_type == GENERAL_SETSET)
        {
            //byte_counter >= 1.  1 holds the setting type
            if(byte_counter == 1)
            {
                settings.databyte[byte_counter] =  temp_data;
                setting_type = temp_data;
                byte_counter++;
            }
            else if(byte_counter == 2)
            {
                num_databytes = temp_data;
                byte_counter++;
            }
            else if(byte_counter < (num_databytes+2))
            {
                settings.databyte[byte_counter-1] = temp_data;
                byte_counter++;
            }
            else if(byte_counter == (num_databytes+2))
            {
                settings.databyte[byte_counter-1] = temp_data;
                if(num_databytes == 1)
                {
                    settings.databyte[3] = 0;
                }
                update_setting();
                transmit_setting();
                byte_counter = 0;
                command = COMMAND_NULL;
            }
        }
        else if(command_type == GENERAL_SETID)
        {   //byte_counter starts at 1 here
            if(temp_data == 0)
            {
                ud_id.databyte[byte_counter-1] = temp_data;
                transmit_id();
                store_id();
                byte_counter = 0;
            }
            else if(byte_counter < (NUM_ID_DATABYTE))
            {
                ud_id.databyte[byte_counter-1] = temp_data;
                byte_counter++;
            }
            else if(byte_counter == (NUM_ID_DATABYTE))
            {
                ud_id.databyte[byte_counter-1] = temp_data;
                transmit_id();
                store_id();
                byte_counter = 0;
                command = COMMAND_NULL;
            }
        }
        else if(command_type == GENERAL_SET_CHAN_ID)
        {
            setting_type = command_type;
            settings.databyte[byte_counter] = temp_data&0x0F;
            update_setting();
            byte_counter = 0;
            command = COMMAND_NULL;
        }
        else if(command_type == GENERAL_ENABLE_BUS)
        {
			if(bus_command != BUS_COMMAND_FAULT)
            {
				bus_command = temp_data;
			}
            byte_counter = 0;
            command = COMMAND_NULL;
        }
        else if(command_type == GENERAL_CONSOLE)
        {
            //takes 3 matching characters so that noise can't do it
            static const uint8 key[3] = {'U', 'D', '3'};
            if(temp_data != key[byte_counter-1])
            {
                byte_counter = 0;
                command = COMMAND_NULL;
            }
            else if(byte_counter == 3)
            {
                byte_counter = 0;
                command = COMMAND_NULL;
                comm_set_mode(COMM_MODE_CONSOLE);
            }
            else
            {
                byte_counter++;
            }
        }
        else
        {
            byte_counter = 0;
            command = COMMAND_NULL;        
        }
    } 
//    test_Control = 0b00;
}


void initialize_uart (void)
{
    //set the UART pins for resistive pull up (the GUI didnt seem to carry this feature through archiving)
    RX_422_SetDriveMode(RX_422_DM_RES_UP);
    RxF_SetDriveMode(RxF_DM_RES_UP);
    UART_1_Start();
    UART1_interrupt_StartEx(UART1_interrupt_ISR);
    temp_data = 0;
    command = 0;
    command_type = 0;
    setting_type = 0;
    byte_counter = 0;
    legacy_divider = Clock_16_GetDividerRegister();
    comm_set_mode(config.comm_mode);
}

void comm_set_mode(uint8 mode)
{
    //the UART gets its clock from Clock_16, so the baud rate can be changed on the fly by changing the divider
    qcw_disarm();
    interrupter1_control_Control = 0;
    if(comm_mode == COMM_MODE_CONSOLE)
    {
        console_tx_flush();
    }
    CyDelay(2);     //let the last characters out

    UART1_interrupt_Disable();
    comm_mode = mode;
    if(mode == COMM_MODE_CONSOLE)
    {
        Clock_16_SetDividerRegister((UART_SOURCE_CLK_HZ/UART_OVERSAMPLE + CONSOLE_BAUD/2)/CONSOLE_BAUD - 1, 1);
    }
    else
    {
        Clock_16_SetDividerRegister(legacy_divider, 1);
    }
    UART_1_ClearRxBuffer();
    command = COMMAND_NULL;
    byte_counter = 0;
    read_ptr = write_ptr;
    UART1_interrupt_ClearPending();
    UART1_interrupt_Enable();

    if(mode == COMM_MODE_CONSOLE)
    {
        console_init();
    }
    qcw_tick_start();       //in both protocols: the pulse limiter runs from it
}

void transmit_telemetry (void)
{
	uint8 message_bytes[17] =
	{
		ASYNC_MSG_TELEMETRY,
        LOW_BITS14(telemetry.bus_v),
        HIGH_BITS14(telemetry.bus_v),
        LOW_BITS14(telemetry.batt_v),
        HIGH_BITS14(telemetry.batt_v),
        LOW_BITS14(telemetry.aux_batt_v),
        HIGH_BITS14(telemetry.aux_batt_v),
        LOW_BITS14(telemetry.temp1),
        LOW_BITS14(telemetry.temp2),
        LOW_BITS14(telemetry.temp3),
        LOW_BITS14(telemetry.bus_status),
        LOW_BITS14(telemetry.avg_power),
        HIGH_BITS14(telemetry.avg_power),
        LOW_BITS14(telemetry.bang_energy),
        HIGH_BITS14(telemetry.bang_energy),
		LOW_BITS14(telemetry.batt_i),
		HIGH_BITS14(telemetry.batt_i)
	};
	
	int i;
	for(i = 0; i<sizeof(message_bytes); i++)
	{
	    UART_1_PutChar(message_bytes[i]);
	}
}


void midi_update_aftertouch(uint8 ic)
{
    int8 buf_index;
    //look for a match between aftertouch_nn and active note numbers, excecute interrupter updates as needed
    for(buf_index = 10; buf_index > 0; buf_index--)
    {
        if(interrupter[ic].note_number[buf_index] == interrupter[ic].aftertouch_nn)
        {
            interrupter[ic].aftertouch[buf_index] = interrupter[ic].aftertouch_val;
            if(interrupter[ic].note_number[0] == interrupter[ic].aftertouch_nn)  //aftertouch is to be applied to active note
            {
                interrupter[ic].aftertouch[0] = interrupter[ic].aftertouch_val;
//                interrupter[ic].pw = midi_note_pw[interrupter[ic].note_number[0]];
                update_interrupter(ic,1);
            }
        }    
    } 
}

void midi_note_on(uint8 ic)
{
    int8 buf_index;
    for(buf_index = 1; buf_index < 11; buf_index++)
    {
        //look for the first available (not active) buffer cell
        if(interrupter[ic].is_active[buf_index] == 0)
        {
            interrupter[ic].is_active[0] = 1;
            interrupter[ic].is_active[buf_index] = 1;   //set as active
            interrupter[ic].note_number[buf_index] = interrupter[ic].note_on_number;
            interrupter[ic].note_number[0] = interrupter[ic].note_on_number;
            interrupter[ic].pb_nn = interrupter[ic].note_on_number;
            interrupter[ic].velocity[buf_index] = interrupter[ic].note_on_velocity;
            interrupter[ic].velocity[0] =  interrupter[ic].note_on_velocity;
            interrupter[ic].aftertouch[0] = 0;
            interrupter[ic].aftertouch[buf_index] = 0;
            interrupter[ic].prd = midi_note_period[interrupter[ic].note_number[0]];
            interrupter[ic].pw = midi_note_pw[interrupter[ic].note_number[0]];
            if(config.pb_reset)
            {
                interrupter[ic].pitch_bend = 8192;
            }
            interrupter[ic].pitch_bend_flag = 1;
            update_interrupter(ic,1);
            return;
        }
    }
}

void midi_note_off(uint8 ic)
{
    int8 buf_index;
    int8 x;
    //look for a match between note-off command and active note numbers, then re-order the cells as needed and execute interrupter updates
    for(buf_index = 10; buf_index > 0; buf_index--)
    {
        if((interrupter[ic].note_number[buf_index] == interrupter[ic].note_off_number)&&(interrupter[ic].is_active[buf_index]))
        {
            //a match has been found
            if(interrupter[ic].note_number[buf_index] == interrupter[ic].note_number[0])
            {
                //the match is the active note, this means we need to turn that note off and regress to the previous note
                interrupter[ic].is_active[buf_index] = 0;
//                interrupter[ic].note_number[buf_index] = 0;
                interrupter[ic].note_number[0] = interrupter[ic].note_number[buf_index - 1];
                interrupter[ic].pb_nn = interrupter[ic].note_number[buf_index - 1];
                interrupter[ic].velocity[0] = interrupter[ic].velocity[buf_index - 1];
                interrupter[ic].aftertouch[0] = interrupter[ic].aftertouch[buf_index - 1];
                interrupter[ic].prd = midi_note_period[interrupter[ic].note_number[0]];
                if(buf_index == 1)
                {
                    interrupter[ic].pw = 0;
                    interrupter[ic].is_active[0] = 0;
                }
                else
                {
                    interrupter[ic].pw = midi_note_pw[interrupter[ic].note_number[0]];  
                    if(config.pb_reset)
                    {
                        interrupter[ic].pitch_bend = 8192;
                    }
                    interrupter[ic].pitch_bend_flag = 1;
                }
                update_interrupter(ic,1);
                return;
            }
            else
            {
                //the match is an inactive note, we need to remove it from the buffer and shift some things around
                for(x = buf_index; x < 10; x++)
                { 
                    interrupter[ic].is_active[x] = interrupter[ic].is_active[x+1];
                    interrupter[ic].note_number[x] = interrupter[ic].note_number[x+1];
                    interrupter[ic].velocity[x] = interrupter[ic].velocity[x+1];
                    interrupter[ic].aftertouch[x] = interrupter[ic].aftertouch[x+1];
                }
                interrupter[ic].is_active[10] = 0;
                interrupter[ic].note_number[10] = 0;
                interrupter[ic].velocity[10] = 0;  
                interrupter[ic].aftertouch[10] = 0;
                return;
            }
        }    
    }
}

void midi_all_sounds_off(void)
{
    uint8 buf_index;
    uint8 i;
    //turn off interrupters manually for immediate turn off
    interrupter1_control_Control = 0;
    
    for(i = 0; i < 2; i++)
    {
        //clear all buffer data
        for(buf_index = 0; buf_index < 11; buf_index++)
        {
            interrupter[i].is_active[buf_index] = 0;
            interrupter[i].note_number[buf_index] = 0;    
        }
        interrupter[i].pw = 0;
        interrupter[i].duty = 0;
    }
}

void update_setting (void)
{  
    uint8 sfflag = system_fault_Read();
    system_fault_Control = 0;   //halt tesla coil operation during updates!
    if(setting_type == SET_SLR_VBUS)
    {
        //only lasts until reboot, see VBUS_BOOT_DEFAULT
        uint16 vbus = settings.databyte[2]|(settings.databyte[3]<<7);
        if(vbus > VBUS_SET_MAX) vbus = VBUS_SET_MAX;
        config.SLR_Vbus = vbus;
    }
    else
    {
        store_setting(setting_type, settings.databyte[2]|(settings.databyte[3]<<7));
    }
    get_configuration();
    configure_ZCD_to_PWM(); 
    initialize_interrupter(); 
    system_fault_Control = sfflag;
}

void transmit_setting (void)
{
    uint8 lower_byte;
    uint8 upper_byte;
    //this function echo's back the setting that was just set
    if(setting_type == SET_MAX_TR_PW)
    {
        lower_byte = LOW_BITS14(config.max_tr_pw);
        upper_byte = HIGH_BITS14(config.max_tr_pw);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
    else if(setting_type == SET_MAX_TR_PRF)
    {
        lower_byte = LOW_BITS14(config.max_tr_prf);
        upper_byte = HIGH_BITS14(config.max_tr_prf);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
    else if(setting_type == SET_MAX_QCW_PW)
    {
        lower_byte = LOW_BITS14(config.max_qcw_pw);
        upper_byte = HIGH_BITS14(config.max_qcw_pw);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);   
    }
    else if(setting_type == SET_MAX_QCW_CURRENT)
    {
        lower_byte = LOW_BITS14(config.max_qcw_current);
        upper_byte = HIGH_BITS14(config.max_qcw_current);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);   
    }
    else if(setting_type == SET_MAX_TR_CURRENT)
    {
        lower_byte = LOW_BITS14(config.max_tr_current);
        upper_byte = HIGH_BITS14(config.max_tr_current);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);    
    }
    else if(setting_type == SET_MAX_CT2_CURRENT)
    {
        lower_byte = LOW_BITS14(config.max_ct2_current);
        upper_byte = HIGH_BITS14(config.max_ct2_current);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);  
    }
    else if(setting_type == SET_MAX_I2T)
    {
        lower_byte = LOW_BITS14(config.max_i2t);
        upper_byte = HIGH_BITS14(config.max_i2t);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);  
    }
    else if(setting_type == SET_TEMP1_MAX)
    {
        lower_byte = LOW_BITS14(config.temp1_max);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte); 
    }
    else if(setting_type == SET_TEMP2_MAX)
    {
        lower_byte = LOW_BITS14(config.temp2_max);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte); 
    }
    else if(setting_type == SET_CT1_RATIO)
    {
        lower_byte = LOW_BITS14(config.ct1_ratio);
        upper_byte = HIGH_BITS14(config.ct1_ratio);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte); 
    }
    else if(setting_type == SET_CT2_RATIO)
    {
        lower_byte = LOW_BITS14(config.ct2_ratio);
        upper_byte = HIGH_BITS14(config.ct2_ratio);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte); 
    }
    else if(setting_type == SET_LEAD_TIME)
    {
        lower_byte = LOW_BITS14(config.lead_time);
        upper_byte = HIGH_BITS14(config.lead_time);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);    
    }
    else if(setting_type == SET_RES_FREQ)
    {
        lower_byte = LOW_BITS14(config.start_freq);
        upper_byte = HIGH_BITS14(config.start_freq);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);    
    }
    else if(setting_type == SET_LOCK_CYCLES)
    {
        lower_byte = LOW_BITS14(config.start_cycles);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte); 
    }
    else if(setting_type == SET_PSB_START_VAL)
    {
        lower_byte = LOW_BITS14(config.psb_start_val);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    else if(setting_type == SET_MAX_TR_DUTY)
    {
        lower_byte = LOW_BITS14(config.max_tr_duty);
        upper_byte = HIGH_BITS14(config.max_tr_duty);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);   
    }
    else if(setting_type == SET_MAX_QCW_DUTY)
    {
        lower_byte = LOW_BITS14(config.max_qcw_duty);
        upper_byte = HIGH_BITS14(config.max_qcw_duty);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);   
    }
    else if(setting_type == SET_TEMP1_SETPOINT)
    {
        lower_byte = LOW_BITS14(config.temp1_setpoint);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    else if(setting_type == SET_HF_GLITCH_DETECT)
    {
        lower_byte = LOW_BITS14(config.hf_glitch_detect);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    else if(setting_type == SET_LF_GLITCH_DETECT)
    {
        lower_byte = LOW_BITS14(config.lf_glitch_detect);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    else if(setting_type == SET_MIN_TR_CURRENT)
    {
        lower_byte = LOW_BITS14(config.min_tr_current);
        upper_byte = HIGH_BITS14(config.min_tr_current);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
    else if(setting_type == SET_EXT_TRIG_ENABLE)
    {
        lower_byte = LOW_BITS14(config.ext_trig_enable);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    else if(setting_type == SET_BATT_LOCKOUT_V)
    {
        lower_byte = LOW_BITS14(config.batt_lockout_v);
        upper_byte = HIGH_BITS14(config.batt_lockout_v);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
    else if(setting_type == SET_CT2_BURDEN)
    {
        lower_byte = LOW_BITS14(config.ct2_burden);
        upper_byte = HIGH_BITS14(config.ct2_burden);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
    else if(setting_type == SET_CT1_BURDEN)
    {
        lower_byte = LOW_BITS14(config.ct1_burden);
        upper_byte = HIGH_BITS14(config.ct1_burden);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
	else if(setting_type == SET_SLR_FSWITCH)
    {
        lower_byte = LOW_BITS14(config.SLR_Fswitch);
        upper_byte = HIGH_BITS14(config.SLR_Fswitch);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
	else if(setting_type == SET_SLR_VBUS)
    {
        lower_byte = LOW_BITS14(config.SLR_Vbus);
        upper_byte = HIGH_BITS14(config.SLR_Vbus);
        UART_1_PutChar(2);
        UART_1_PutChar(lower_byte);
        UART_1_PutChar(upper_byte);
    }
	else if(setting_type == SET_PSSCHEME)
    {
        lower_byte = LOW_BITS14(config.PSscheme);
        UART_1_PutChar(1);
        UART_1_PutChar(lower_byte);
    }
    
}

void transmit_id (void)
{
    //transmits the ud_id structure
    uint8 id_index;
    uint8 skip = 0;
    for(id_index = 0; id_index < NUM_ID_DATABYTE; id_index++)
    {
        if(!skip)
        {
            UART_1_PutChar(ud_id.databyte[id_index]);
//            CyDelayUs(10);
            if(ud_id.databyte[id_index] == 0)
            {
                skip = 1;
            }
        }
    }
}
 

/* [] END OF FILE */
