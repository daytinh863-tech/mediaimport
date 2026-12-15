#import <Foundation/Foundation.h>
#import <Photos/Photos.h>
#import <sys/stat.h>
#import <fcntl.h>
#import <unistd.h>
#import <errno.h>

int main(int argc, char *argv[]) {
    @autoreleasepool {
        if (argc != 2) {
            fprintf(stderr, "usage: mediaimport <video>\n");
            return 2;
        }
        const char *path = argv[1];

        if (strcmp(path, "--clear") == 0) {
            PHFetchResult *all = [PHAsset fetchAssetsWithOptions:nil];
            NSUInteger n = all.count;
            if (n == 0) { printf("EMPTY\n"); return 0; }
            NSError *derr = nil;
            BOOL dok = [[PHPhotoLibrary sharedPhotoLibrary] performChangesAndWait:^{
                [PHAssetChangeRequest deleteAssets:all];
            } error:&derr];
            if (!dok) {
                fprintf(stderr, "delete failed (auth=%ld): %s\n",
                        (long)[PHPhotoLibrary authorizationStatus],
                        derr.description.UTF8String ?: "unknown");
                return 1;
            }
            printf("DELETED %lu\n", (unsigned long)n);
            return 0;
        }

        struct stat st;
        int sr = stat(path, &st);
        int se = errno;
        int fd = (sr == 0) ? open(path, O_RDONLY) : -1;
        int oe = errno;
        if (fd >= 0) close(fd);
        BOOL nsfm = [[NSFileManager defaultManager] fileExistsAtPath:@(path)];
        char cwd[1024] = "?";
        getcwd(cwd, sizeof cwd);

        if (sr != 0 || fd < 0) {
            fprintf(stderr, "file not readable: path=%s uid=%d cwd=%s stat=%d(%s) open=%s nsfm=%d\n",
                    path, (int)getuid(), cwd, sr, sr ? strerror(se) : "ok",
                    fd < 0 ? strerror(oe) : "ok", (int)nsfm);
            return 3;
        }

        NSURL *url = [NSURL fileURLWithPath:@(path)];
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
