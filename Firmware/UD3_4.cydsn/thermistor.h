/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */

#ifndef THERMISTOR_H
#define THERMISTOR_H
#include <cytypes.h>
#define TEMP_INC 5
#define RES_TABLE_SIZE 32

#define RES_SHORT       270 //internal resistance to DAC
#define THERM_DAC_VAL   23
#define THERM_DAC_STEP  8   //micro amps

#define TEMP1_FAULT     0b0001
#define TEMP2_FAULT     0b0010

#define TEMP_FAULT_COUNTER_MAX  5

/* DMA Configuration for therm_dma */
#define therm_dma_BYTES_PER_BURST 2
#define therm_dma_REQUEST_PER_BURST 1
#define therm_dma_SRC_BASE (CYDEV_PERIPH_BASE)
#define therm_dma_DST_BASE (therm_sample)


uint16 therm_sample[2];

extern const uint8 temp_table[32];
extern const uint16 res_table[32];

uint16 temp_fault_counter;

void initialize_thermistor(void);
uint8 get_temp(uint8 input);
uint8 run_temp_check(void);

#endif

//[] END OF FILE
