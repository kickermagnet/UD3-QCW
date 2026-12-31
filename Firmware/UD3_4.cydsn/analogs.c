/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */

#include <device.h>
#include <math.h>
#include "telemetry.h"
#include "charging.h"
#include "analogs.h"
#include "ZCDtoPWM.h"

// Analog values array
uint16 ADC_sample[4];
uint16 ADC_sample_buf[4];
volatile uint16 bus_filt;


double battery_i_sum = 0.0;
double power_sum = 0.0;
uint16 sample_count = 0;


static uint16 read_bus_voltage(uint8 input)
{
    //whole numbers only: this runs twice in every ADC interrupt, and floating point took most of the time between two of them.
    //Rounds the same as before
    const uint32 ratio = (BUSV_R_TOP+BUSV_R_BOT)/BUSV_R_BOT;
    return (uint16)((2u*ratio*ADC_sample[input] + 819u)/(2u*819u));
}

CY_ISR(ADC_data_ready_ISR)
{
	// Save the buffer
	int i;
	for(i = 0; i < 4; i++)
	{
		ADC_sample[i] = ADC_sample_buf[i];
	}
	
    // read the battery voltage
    telemetry.batt_v = read_bus_voltage(BATTERY);
	
    // read the bus voltage
    telemetry.bus_v = read_bus_voltage(BUS);
    bus_filt = (bus_filt + (ADC_sample[BUS]<<3) + 1)>>1;    //settles in about 0.3mS, faster than the bus can droop

	control_precharge();
		
	// read the battery current
	float batt_i_temp = (float)ADC_sample[2]*params.Idc_fs;
		
	if(sample_count < 2000)
	{
		if(batt_i_temp != 0)
		{
			battery_i_sum += batt_i_temp * batt_i_temp;
			power_sum += batt_i_temp * telemetry.batt_v;	
		}
		sample_count++;
	}
	
	// If we have enough samples, compute the RMS current and instantaneous power
	if(sample_count == 2000)
	{
		telemetry.batt_i = (uint16)(sqrt(battery_i_sum / 2000.0) * 100.0);
		telemetry.avg_power = power_sum / 2000.0;
		sample_count = 0;
		battery_i_sum = 0;
		power_sum = 0.0;
	}	
}

void initialize_analogs(void)
{
    ADC_Start();
    
    /* Variable declarations for ADC_DMA */
    /* Move these variable declarations to the top of the function */
    uint8 ADC_DMA_Chan;
    uint8 ADC_DMA_TD[1];

    ADC_DMA_Chan = ADC_DMA_DmaInitialize(ADC_DMA_BYTES_PER_BURST, ADC_DMA_REQUEST_PER_BURST, 
        HI16(ADC_DMA_SRC_BASE), HI16(ADC_DMA_DST_BASE));
    ADC_DMA_TD[0] = CyDmaTdAllocate();
    CyDmaTdSetConfiguration(ADC_DMA_TD[0], 8, ADC_DMA_TD[0], TD_INC_DST_ADR);
    CyDmaTdSetAddress(ADC_DMA_TD[0], LO16((uint32)ADC_SAR_WRK0_PTR), LO16((uint32)ADC_sample_buf));
    CyDmaChSetInitialTd(ADC_DMA_Chan, ADC_DMA_TD[0]);
    CyDmaChEnable(ADC_DMA_Chan, 1);  
    ADC_data_ready_StartEx(ADC_data_ready_ISR);	
}

/* [] END OF FILE */
