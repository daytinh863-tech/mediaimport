#import <Foundation/Foundation.h>
#import <Photos/Photos.h>

int main(int argc, char *argv[]) {
    @autoreleasepool {
        if (argc != 2) {
            fprintf(stderr, "usage: mediaimport <video>\n");
            return 2;
        }
        NSURL *url = [NSURL fileURLWithPath:@(argv[1])];
        if (![[NSFileManager defaultManager] fileExistsAtPath:url.path]) {
            fprintf(stderr, "file not found\n");
            return 3;
        }

        __block NSString *assetId = nil;
        NSError *error = nil;
        BOOL ok = [[PHPhotoLibrary sharedPhotoLibrary] performChangesAndWait:^{
            PHAssetChangeRequest *req =
                [PHAssetChangeRequest creationRequestForAssetFromVideoAtFileURL:url];
            assetId = req.placeholderForCreatedAsset.localIdentifier;
        } error:&error];

        if (!ok || !assetId) {
            fprintf(stderr, "import failed (auth=%ld): %s\n",
                    (long)[PHPhotoLibrary authorizationStatus],
                    error.description.UTF8String ?: "unsupported video");
            return 1;
        }
        printf("OK %s\n", assetId.UTF8String);
    }
    return 0;
}
