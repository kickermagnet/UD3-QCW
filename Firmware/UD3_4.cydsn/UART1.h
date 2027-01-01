/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#ifndef UART1_H
#define UART1_H
#include <cytypes.h>
#define COMMAND_NULL        0x00
#define COMMAND_MASK        0x80
#define COMMAND_GENERAL     0x80
#define COMMAND_TR1         0x90
#define COMMAND_TR2         0xA0
#define COMMAND_QCW         0xB0
#define COMMAND_ONE_SHOT    0xC0
#define COMMAND_STOP        0xF0
//#define COMMAND_WHOTHERE    0xF1
#define COMMAND_KEEPALIVE   0xFF

#define GENERAL_READID      0x00
#define GENERAL_SETID       0x01
#define GENERAL_READSET     0x02
#define GENERAL_SETSET      0x03
#define GENERAL_RESET       0x04
#define GENERAL_SET_CHAN_ID 0x05
#define GENERAL_TELEMETRY   0x06
#define GENERAL_ENABLE_BUS  0x07
#define GENERAL_CONSOLE     0x08    //followed by 'U' 'D' '3': switch to the ASCII console

#define SET_MAX_TR_PW       0x00
#define SET_MAX_TR_PRF      0x01
#define SET_MAX_QCW_PW      0x02
#define SET_MAX_QCW_CURRENT 0x03
#define SET_MAX_TR_CURRENT  0x04
#define SET_MAX_CT2_CURRENT 0x05
#define SET_MAX_I2T         0x06
#define SET_TEMP1_MAX       0x07
#define SET_TEMP2_MAX       0x08
#define SET_CT1_RATIO       0x09
#define SET_CT2_RATIO       0x0A
#define SET_LEAD_TIME       0x0B
#define SET_RES_FREQ        0x0C
#define SET_LOCK_CYCLES     0x0D
#define SET_PSB_START_VAL   0x0E
#define SET_MAX_TR_DUTY     0x0F
#define SET_MAX_QCW_DUTY    0x10
#define SET_TEMP1_SETPOINT  0x11
#define SET_HF_GLITCH_DETECT  0x12
#define SET_LF_GLITCH_DETECT  0x13
#define SET_MIN_TR_CURRENT  0x14
#define SET_EXT_TRIG_ENABLE 0x15
#define SET_BATT_LOCKOUT_V  0x16
#define SET_CT2_BURDEN      0x17
#define SET_CT1_BURDEN      0x18
#define SET_RAMP_VMAX       0x23
#define SET_DRIVE_DELAY     0x24
#define SET_SOFT_CURRENT    0x25
#define SET_PRI_L           0x26
#define SET_START_CURRENT   0x27
#define SET_START_DRIVE     0x28
#define SET_START_RISE      0x29
#define SET_START_DETECT    0x2A
#define SET_START_TIMEOUT   0x2B
#define SET_START_MISS      0x2C
#define SET_LOW_LEAD        0x2D
#define SET_MIN_ON          0x2E
#define SET_MIN_FREQ        0x2F
#define SET_SLR_FSWITCH		0x19
#define SET_SLR_VBUS		0x20
#define SET_PSSCHEME		0x21
#define SET_COMM_MODE		0x22
	
#define ASYNC_MSG_TELEMETRY 0x80
#define ASYNC_MSG_EXT_TRIG  0x90

#define NUM_QCW_DATABYTE    2
#define NUM_TR_DATABYTE     6
#define NUM_SET_DATABYTE    5
#define NUM_ID_DATABYTE     10
#define NUM_OS_DATABYTE     3

extern volatile uint8 write_ptr;
extern volatile uint8 read_ptr;
extern volatile uint8 comm_mode;    //COMM_MODE_CONSOLE or COMM_MODE_LEGACY, what is running right now
extern uint8 buffer[256];

uint8 num_databytes;

typedef struct
{
    uint8 databyte[NUM_SET_DATABYTE];
}setting;
volatile setting settings;

typedef struct
{
    uint8 databyte[NUM_ID_DATABYTE];
}identity;
volatile identity ud_id;

typedef struct
{
    uint8 databyte[NUM_TR_DATABYTE]; 
}tr_control;
volatile tr_control tr1_ctrl;
volatile tr_control tr2_ctrl; 

typedef struct
{
    uint8 databyte[NUM_QCW_DATABYTE];
    uint8 byte_counter;
    uint32 glitch_counter;
}qcw_control;
volatile qcw_control qcw_ctrl;

typedef struct
{
    uint8 databyte[NUM_OS_DATABYTE];
}os_control;
volatile os_control one_shot;

typedef struct
{
    uint8 is_active[11];      //the 0th entry holds newest data, cells 1:10 hold the buffer
    uint8 note_number[11];
    uint8 velocity[11];
    uint8 aftertouch[11];
    uint8 aftertouch_nn;
    uint8 aftertouch_val;
    uint8 note_off_number;
    uint8 note_off_velocity;
} midi_buffer;

void initialize_uart(void);
void comm_set_mode(uint8 mode);
void handle_uart(void);
void update_setting(void);
void transmit_setting(void);
void transmit_telemetry(void);
void midi_note_on(uint8 ic);
void midi_note_off(uint8 ic);
void midi_all_sounds_off(void);
void midi_update_aftertouch(uint8 ic);
void transmit_id (void);

#endif
//[] END OF FILE
