#ifndef BOOTLOADER_IMAGE_H
#define BOOTLOADER_IMAGE_H

#include <stdint.h>

// Embedded AX8052 bootloader (see tools/gen_bootloader_image.py). g_bootloader_image_addr
// is the flash base address; index 0 of the array is the byte at that address.
extern const uint8_t g_bootloader_image[];
extern const uint32_t g_bootloader_image_len;
extern const uint16_t g_bootloader_image_addr;

#endif
