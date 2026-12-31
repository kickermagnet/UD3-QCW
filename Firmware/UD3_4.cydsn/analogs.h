/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */

#ifndef ANALOGS_H
#define ANALOGS_H
#include <cytypes.h>
/* DMA Configuration for ADC_DMA */
#define ADC_DMA_BYTES_PER_BURST 2
#define ADC_DMA_REQUEST_PER_BURST 1
#define ADC_DMA_SRC_BASE (CYDEV_PERIPH_BASE)
#define ADC_DMA_DST_BASE (CYDEV_SRAM_BASE)

static const uint32 BUSV_R_TOP = 500000;
static const uint32 BUSV_R_BOT = 5000;

//bus voltage for the ramp: ADC counts x8, lightly filtered. The voltage in telemetry is rounded to 1V
extern volatile uint16 bus_filt;
#define BUS_FILT_NUM 6552u      //bus_filt = V*BUS_FILT_NUM/BUS_FILT_DEN, 8*819 counts per volt and a 101:1 divider
#define BUS_FILT_DEN 101u
#define BUS_FILT_TO_DECIVOLTS(x) (((uint32)(x)*1010u + 3276u)/6552u)

void initialize_analogs(void);
uint16 read_ADC(uint8 input); //returns raw 12 bit ADC value
uint16 read_POT(uint8 input); //returns 12bit for pot value 
void zero_current_sensor(void); // Zeros the current sensor
void get_vref(void);

#endif
//[] END OF FILE
