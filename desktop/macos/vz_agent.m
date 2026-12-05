// SPDX-License-Identifier: Apache-2.0
#import "vz_agent.h"
#import <Foundation/Foundation.h>
#import <Virtualization/Virtualization.h>
#include <stdio.h>

static const uint32_t SCGraphPort = 18452;
static const uint32_t SCModelPort = 11434;
static const uint32_t SCAgentPort = 50051;

static void report(char *buffer, size_t capacity, NSString *message) {
    if (buffer && capacity) {
        snprintf(buffer, capacity, "%s", message.UTF8String ?: "Virtualization.framework error");
    }
}

static NSURL *fileURL(const char *path, BOOL directory) {
    return [NSURL fileURLWithFileSystemRepresentation:path isDirectory:directory relativeToURL:nil];
}

// Socket workers may outlive the running guest. Keep Apple's socket object
// alive until its descriptor is idle and release it on its original VM queue.
@interface SCVZConnection : NSObject
@property(nonatomic, strong) dispatch_queue_t queue;
@property(nonatomic, strong) VZVirtioSocketConnection *socket;
@end
@implementation SCVZConnection
- (void)dealloc {
    // A worker can reject immediately inside the listener delegate. Queue
    // the close so the delegate returns before Apple's connection is closed.
    VZVirtioSocketConnection *socket = _socket;
    dispatch_async(_queue, ^{ [socket close]; });
}
@end

static SCVZConnection *holdSocket(VZVirtioSocketConnection *socket, dispatch_queue_t queue) {
    SCVZConnection *handle = [SCVZConnection new];
    handle.queue = queue;
    handle.socket = socket;
    return handle;
}

@interface SCVZHost : NSObject <VZVirtioSocketListenerDelegate>
@property(nonatomic, strong) dispatch_queue_t queue;
@property(nonatomic, strong) VZVirtualMachine *machine;
@property(nonatomic, strong) VZVirtioSocketListener *graph;
@property(nonatomic, strong) VZVirtioSocketListener *model;
@property(nonatomic) sc_vz_accept_cb accept;
@property(nonatomic) void *context;
@end

@implementation SCVZHost
- (VZVirtioSocketDevice *)socketDevice {
    return (VZVirtioSocketDevice *)self.machine.socketDevices.firstObject;
}

- (void)listen {
    self.graph = [VZVirtioSocketListener new];
    self.model = [VZVirtioSocketListener new];
    self.graph.delegate = self;
    self.model.delegate = self;
    [self.socketDevice setSocketListener:self.graph forPort:SCGraphPort];
    [self.socketDevice setSocketListener:self.model forPort:SCModelPort];
}

- (BOOL)listener:(VZVirtioSocketListener *)listener
    shouldAcceptNewConnection:(VZVirtioSocketConnection *)connection
             fromSocketDevice:(VZVirtioSocketDevice *)device {
    if (!self.accept || device != self.socketDevice || (listener != self.graph && listener != self.model)) {
        return NO;
    }
    int fd = connection.fileDescriptor;
    if (fd < 0) return NO;
    uint32_t port = listener == self.graph ? SCGraphPort : SCModelPort;
    self.accept(self.context, port, fd, (__bridge_retained void *)holdSocket(connection, self.queue));
    return YES;
}

- (void)detach {
    self.accept = NULL;
    self.context = NULL;
    self.graph.delegate = nil;
    self.model.delegate = nil;
    if (self.graph) [self.socketDevice removeSocketListenerForPort:SCGraphPort];
    if (self.model) [self.socketDevice removeSocketListenerForPort:SCModelPort];
    self.graph = nil;
    self.model = nil;
}

- (void)stopWithSignal:(dispatch_semaphore_t)signal {
    if (!self.machine.canStop) {
        dispatch_semaphore_signal(signal);
        return;
    }
    [self.machine stopWithCompletionHandler:^(NSError *error) {
        (void)error;
        self.machine = nil;
        dispatch_semaphore_signal(signal);
    }];
}
@end

static VZVirtualMachineConfiguration *configuration(NSURL *kernel, NSURL *initrd, NSURL *work) {
    VZLinuxBootLoader *boot = [[VZLinuxBootLoader alloc] initWithKernelURL:kernel];
    boot.initialRamdiskURL = initrd;
    boot.commandLine = @"rdinit=/init";

    VZSharedDirectory *directory = [[VZSharedDirectory alloc] initWithURL:work readOnly:YES];
    VZVirtioFileSystemDeviceConfiguration *fs =
        [[VZVirtioFileSystemDeviceConfiguration alloc] initWithTag:@"strandcase-work"];
    fs.share = [[VZSingleDirectoryShare alloc] initWithDirectory:directory];

    VZVirtualMachineConfiguration *config = [VZVirtualMachineConfiguration new];
    config.bootLoader = boot;
    config.CPUCount = 2;
    config.memorySize = 1024ULL * 1024 * 1024;
    config.directorySharingDevices = @[fs];
    config.socketDevices = @[[[VZVirtioSocketDeviceConfiguration alloc] init]];
    config.entropyDevices = @[[[VZVirtioEntropyDeviceConfiguration alloc] init]];
    return config;
}

void *sc_vz_start(const char *kernel, const char *initrd, const char *work,
                  sc_vz_accept_cb accept, void *ctx, char *error, size_t error_len) {
    @autoreleasepool {
        if (!kernel || !initrd || !work || !accept) {
            report(error, error_len, @"Missing kernel, initramfs, shared directory or socket callback");
            return NULL;
        }
        if (![VZVirtualMachine isSupported]) {
            report(error, error_len, @"Apple virtualization is unavailable on this Mac");
            return NULL;
        }
        SCVZHost *host = [SCVZHost new];
        host.queue = dispatch_queue_create("io.github.rainmana.strandcase.agent-vm", DISPATCH_QUEUE_SERIAL);
        NSURL *kernelURL = fileURL(kernel, NO), *initrdURL = fileURL(initrd, NO), *workURL = fileURL(work, YES);
        dispatch_semaphore_t started = dispatch_semaphore_create(0);
        __block NSError *failure;
        __block BOOL abandoned = NO;
        __block BOOL didStart = NO;
        dispatch_async(host.queue, ^{
            VZVirtualMachineConfiguration *config = configuration(kernelURL, initrdURL, workURL);
            if (![config validateWithError:&failure]) {
                dispatch_semaphore_signal(started);
                return;
            }
            host.machine = [[VZVirtualMachine alloc] initWithConfiguration:config queue:host.queue];
            [host.machine startWithCompletionHandler:^(NSError *startError) {
                failure = startError;
                didStart = !startError;
                if (abandoned && didStart) [host stopWithSignal:dispatch_semaphore_create(0)];
                dispatch_semaphore_signal(started);
            }];
        });
        if (dispatch_semaphore_wait(started, dispatch_time(DISPATCH_TIME_NOW, 30 * NSEC_PER_SEC))) {
            // A delayed completion must never activate the Rust callback.
            dispatch_sync(host.queue, ^{
                abandoned = YES;
                if (didStart) [host stopWithSignal:dispatch_semaphore_create(0)];
            });
            report(error, error_len, @"Timed out starting the Apple virtual machine");
            return NULL;
        }
        if (failure) {
            report(error, error_len, failure.localizedDescription);
            return NULL;
        }
        dispatch_sync(host.queue, ^{
            host.accept = accept;
            host.context = ctx;
            [host listen];
        });
        return (__bridge_retained void *)host;
    }
}

void *sc_vz_connect(void *vm, uint32_t guest_port, int *fd, char *error, size_t error_len) {
    @autoreleasepool {
        if (fd) *fd = -1;
        if (!vm || !fd || guest_port != SCAgentPort) {
            report(error, error_len, @"Invalid guest socket port or VM handle");
            return NULL;
        }
        SCVZHost *host = (__bridge SCVZHost *)vm;
        dispatch_semaphore_t connected = dispatch_semaphore_create(0);
        dispatch_queue_t queue = host.queue;
        __block SCVZConnection *handle;
        __block NSString *failure;
        __block int descriptor = -1;
        dispatch_async(queue, ^{
            if (host.machine.state != VZVirtualMachineStateRunning || !host.socketDevice) {
                failure = @"The Apple virtual machine is stopped";
                dispatch_semaphore_signal(connected);
                return;
            }
            [host.socketDevice connectToPort:guest_port completionHandler:^(VZVirtioSocketConnection *connection, NSError *connectError) {
                if (connection && !connectError) {
                    descriptor = connection.fileDescriptor;
                    if (descriptor >= 0) handle = holdSocket(connection, queue);
                }
                failure = connectError.localizedDescription;
                dispatch_semaphore_signal(connected);
            }];
        });
        if (dispatch_semaphore_wait(connected, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))) {
            report(error, error_len, @"Timed out connecting to the guest agent");
            return NULL;
        }
        if (!handle) {
            report(error, error_len, failure ?: @"The guest agent socket is unavailable");
            return NULL;
        }
        *fd = descriptor;
        return (__bridge_retained void *)handle;
    }
}

bool sc_vz_running(void *vm) {
    @autoreleasepool {
        if (!vm) return false;
        SCVZHost *host = (__bridge SCVZHost *)vm;
        __block BOOL running;
        dispatch_sync(host.queue, ^{ running = host.machine && host.machine.state == VZVirtualMachineStateRunning; });
        return running;
    }
}

void sc_vz_stop(void *vm) {
    @autoreleasepool {
        if (!vm) return;
        SCVZHost *host = (__bridge_transfer SCVZHost *)vm;
        dispatch_semaphore_t stopped = dispatch_semaphore_create(0);
        dispatch_sync(host.queue, ^{
            [host detach];
            [host stopWithSignal:stopped];
        });
        dispatch_semaphore_wait(stopped, dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC));
    }
}

void sc_vz_connection_release(void *connection) {
    @autoreleasepool {
        (void)(__bridge_transfer SCVZConnection *)connection;
    }
}
