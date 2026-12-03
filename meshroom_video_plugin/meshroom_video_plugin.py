import os
import sys
import cv2
import argparse
import tempfile
import shutil
import subprocess
import time
import re
import json
from datetime import datetime, timedelta
from pathlib import Path
import math

# Try to import third-party libraries for metadata handling
try:
    import pyexiv2
    HAS_PYEXIV2 = True
except ImportError:
    HAS_PYEXIV2 = False

try:
    import ffmpeg
    HAS_FFMPEG = True
except ImportError:
    HAS_FFMPEG = False

# Check for ExifTool availability
def check_exiftool():
    try:
        process = subprocess.run(["exiftool", "-ver"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return process.returncode == 0
    except (FileNotFoundError, subprocess.SubprocessError):
        return False

HAS_EXIFTOOL = check_exiftool()

class MeshroomVideoPlugin:
    """
    Plugin for Meshroom to process video files and generate 3D models.
    This plugin extracts frames from a video file and feeds them into Meshroom's photogrammetry pipeline.
    """
    
    def __init__(self, video_path, output_dir, frame_interval=1, quality='high', meshroom_bin=None, verbose=False, keep_metadata=False, rotate=None):
        """
        Initialize the plugin with the given parameters.
        
        Args:
            video_path (str): Path to the input video file
            output_dir (str): Path to the output directory for the 3D model
            frame_interval (int): Extract a frame every N frames (default: 1)
            quality (str): Quality setting for the 3D model ('low', 'medium', 'high')
            meshroom_bin (str): Path to the Meshroom binary, if not in PATH
            verbose (bool): Show detailed information
            keep_metadata (bool): Preserve metadata from video in extracted frames
            rotate (int/str): Rotation to apply to frames (0, 90, 180, 270, 'auto')
        """
        self.video_path = video_path
        self.output_dir = output_dir
        self.frame_interval = frame_interval
        self.quality = quality
        self.verbose = verbose
        self.keep_metadata = keep_metadata
        self.rotate = rotate
        
        # Variables para almacenar metadatos del video
        self.video_rotation = 0
        self.video_width = 0
        self.video_height = 0
        
        # Check if metadata extraction is available
        if self.keep_metadata and not HAS_PYEXIV2:
            print("Warning: pyexiv2 module is not installed. Metadata extraction will be disabled.")
            print("To install, run: pip install pyexiv2")
            self.keep_metadata = False
        
        # Try to find Meshroom binary
        if meshroom_bin:
            self.meshroom_bin = meshroom_bin
        else:
            # Try to find meshroom in PATH
            self.meshroom_bin = self._find_meshroom_binary()
            
        # Create temporary directory for extracted frames
        self.temp_frames_dir = tempfile.mkdtemp(prefix="meshroom_video_")
        
        # Create output directory if it doesn't exist
        os.makedirs(self.output_dir, exist_ok=True)
    
    def _rotate_image(self, image, rotation):
        """Rotate an image by the specified angle
        
        Args:
            image: OpenCV image (numpy array)
            rotation: Angle to rotate (90, 180, 270 degrees)
            
        Returns:
            Rotated image
        """
        if rotation == 90:
            return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
        elif rotation == 180:
            return cv2.rotate(image, cv2.ROTATE_180)
        elif rotation == 270 or rotation == -90:
            return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
        else:
            return image
        
    def _find_meshroom_binary(self):
        """Find Meshroom binary in common locations"""
        # Common locations for Meshroom binary
        common_locations = [
            "meshroom",  # If in PATH
            r"C:\Program Files\Meshroom\meshroom.exe",  # Windows
            r"C:\Program Files\Meshroom\meshroom_batch.exe",  # Windows (older versions)
            r"C:\Program Files (x86)\Meshroom\meshroom.exe",  # Windows 32-bit
            r"C:\Program Files (x86)\Meshroom\meshroom_batch.exe",  # Windows 32-bit (older versions)
            "/usr/local/bin/meshroom",  # Linux
            "/usr/local/bin/meshroom_batch",  # Linux (older versions)
            "/Applications/Meshroom.app/Contents/MacOS/meshroom",  # macOS
            "/Applications/Meshroom.app/Contents/MacOS/meshroom_batch"  # macOS (older versions)
        ]
        
        for location in common_locations:
            try:
                # Check if the binary exists and is executable
                if os.path.isfile(location) and os.access(location, os.X_OK):
                    return location
                # Try to run the command
                subprocess.run([location, "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                return location
            except (FileNotFoundError, PermissionError, subprocess.SubprocessError):
                continue
                
        raise FileNotFoundError(
            "Meshroom binary not found. Please install Meshroom or provide the path to the binary."
        )
    
    def extract_frames(self):
        """Extract frames from the video file"""
        print(f"Extracting frames from {self.video_path}...")
        
        # Open the video file
        video = cv2.VideoCapture(self.video_path)
        
        # Check if video opened successfully
        if not video.isOpened():
            raise ValueError(f"Could not open video file: {self.video_path}")
            
        # Get video properties
        frame_count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = video.get(cv2.CAP_PROP_FPS)
        width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
        
        print(f"Video info: {width}x{height} resolution, {frame_count} frames, {fps} FPS")
        
        # Determine rotation based on parameters and video metadata
        rotation_angle = None
        
        # If explicit rotation is provided, use it
        if self.rotate is not None:
            if self.rotate == 'auto':
                # Use detected rotation from video metadata
                if hasattr(self, 'video_rotation') and self.video_rotation:
                    rotation_angle = self.video_rotation
                    print(f"Auto-rotation: Using {rotation_angle} degrees from video metadata")
            elif self.rotate in [0, 90, 180, 270]:
                rotation_angle = self.rotate
                print(f"Applying rotation of {rotation_angle} degrees to extracted frames")
        
        # Calculate the total number of frames to extract
        frames_to_extract = frame_count // self.frame_interval
        
        # Create default metadata if not extracted from video file
        default_metadata = self._create_default_metadata(width, height, fps)
        
        # Try to get metadata from original video if possible
        video_metadata = None
        if self.keep_metadata:
            try:
                video_metadata = self._extract_video_metadata()
            except Exception as e:
                print(f"Warning: Could not extract metadata from video: {str(e)}")
        
        # Print more detailed summary of metadata and rotation settings
        if self.verbose:
            print("\n=== Processing Summary ===")
            print(f"Video: {os.path.basename(self.video_path)}")
            print(f"Resolution: {width}x{height} pixels")
            print(f"Frame rate: {fps} FPS")
            print(f"Total frames: {frame_count}")
            print(f"Extracting: {frames_to_extract} frames (every {self.frame_interval} frames)")
            
            if rotation_angle is not None:
                print(f"Rotation: {rotation_angle}° applied to all frames")
                
            if video_metadata:
                # Show key photography parameters
                print("\nPhotography Parameters:")
                if 'Exif.Photo.FocalLength' in video_metadata:
                    print(f"  Focal Length: {video_metadata.get('Exif.Photo.FocalLength', 'Unknown')}")
                if 'Exif.Photo.FocalLengthIn35mmFilm' in video_metadata:
                    print(f"  35mm Equivalent: {video_metadata.get('Exif.Photo.FocalLengthIn35mmFilm', 'Unknown')}mm")
                if 'Exif.Photo.FNumber' in video_metadata:
                    f_num = video_metadata.get('Exif.Photo.FNumber', '0')
                    if '/' in f_num:
                        num, denom = f_num.split('/')
                        f_val = float(num) / float(denom)
                        print(f"  Aperture: f/{f_val:.1f}")
                if 'Exif.Photo.ISOSpeedRatings' in video_metadata:
                    print(f"  ISO: {video_metadata.get('Exif.Photo.ISOSpeedRatings', 'Unknown')}")
                if 'Exif.Photo.ExposureTime' in video_metadata:
                    print(f"  Exposure: {video_metadata.get('Exif.Photo.ExposureTime', 'Unknown')}")
                    
                # Show GPS coordinates if available
                has_gps = all(k in video_metadata for k in 
                              ['Exif.GPSInfo.GPSLatitude', 'Exif.GPSInfo.GPSLatitudeRef',
                               'Exif.GPSInfo.GPSLongitude', 'Exif.GPSInfo.GPSLongitudeRef'])
                if has_gps:
                    print("\nGPS Information:")
                    lat = f"{video_metadata.get('Exif.GPSInfo.GPSLatitudeRef', '')} {video_metadata.get('Exif.GPSInfo.GPSLatitude', '')}"
                    lon = f"{video_metadata.get('Exif.GPSInfo.GPSLongitudeRef', '')} {video_metadata.get('Exif.GPSInfo.GPSLongitude', '')}"
                    print(f"  Coordinates: {lat}, {lon}")
                    if 'Exif.GPSInfo.GPSAltitude' in video_metadata:
                        print(f"  Altitude: {video_metadata.get('Exif.GPSInfo.GPSAltitude', 'Unknown')}")
                
                # Show drone telemetry if available
                has_gimbal = hasattr(self, 'gimbal_pitch') and hasattr(self, 'gimbal_roll') and hasattr(self, 'gimbal_yaw')
                if has_gimbal:
                    print("\nDrone Telemetry:")
                    print(f"  Gimbal: Pitch {self.gimbal_pitch}°, Roll {self.gimbal_roll}°, Yaw {self.gimbal_yaw}°")
                    if hasattr(self, 'flight_speed'):
                        print(f"  Flight Speed: {self.flight_speed} m/s")
            
            print("\nMetadata preservation: " + ("Enabled" if self.keep_metadata else "Disabled"))
            print("===================================\n")
        
        # Extract frames
        count = 0
        extracted = 0
        
        # Setup progress tracking
        start_time = time.time()
        last_progress_update = start_time
        progress_interval = 2  # Update progress every 2 seconds
        
        while True:
            success, frame = video.read()
            if not success:
                break
                
            if count % self.frame_interval == 0:
                # Apply rotation if needed
                if rotation_angle is not None:
                    if rotation_angle == 90:
                        frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
                    elif rotation_angle == 180:
                        frame = cv2.rotate(frame, cv2.ROTATE_180)
                    elif rotation_angle == 270:
                        frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                
                # Calculate timestamp for this frame (in seconds since start)
                timestamp = count / fps
                
                # Save frame as a JPG file
                frame_path = os.path.join(self.temp_frames_dir, f"frame_{extracted:06d}.jpg")
                cv2.imwrite(frame_path, frame)
                
                # Add metadata if enabled
                if self.keep_metadata and HAS_PYEXIV2:
                    try:
                        self._apply_metadata_to_frame(frame_path, video_metadata, default_metadata, timestamp)
                        if self.verbose and extracted % 10 == 0:  # Log every 10th frame to avoid too much output
                            print(f"  Applied metadata to frame {extracted} (timestamp: {timestamp:.2f}s)")
                    except Exception as e:
                        if self.verbose:
                            print(f"Warning: Could not apply metadata to frame {extracted}: {str(e)}")
                
                extracted += 1
                
                # Show progress
                current_time = time.time()
                if current_time - last_progress_update >= progress_interval or extracted == frames_to_extract:
                    elapsed = current_time - start_time
                    progress = (count / frame_count) * 100
                    frames_per_second = extracted / max(elapsed, 0.1)
                    remaining_frames = frames_to_extract - extracted
                    remaining_time = remaining_frames / max(frames_per_second, 0.1)
                    
                    # Format time
                    if remaining_time > 3600:
                        time_str = f"{int(remaining_time/3600)}h {int((remaining_time%3600)/60)}m"
                    elif remaining_time > 60:
                        time_str = f"{int(remaining_time/60)}m {int(remaining_time%60)}s"
                    else:
                        time_str = f"{int(remaining_time)}s"
                    
                    print(f"Progress: [{extracted}/{frames_to_extract}] {progress:.1f}% - {frames_per_second:.1f} frames/s - ETA: {time_str}")
                    last_progress_update = current_time
                    
            count += 1
            
        # Release video
        video.release()
        
        print(f"Extracted {extracted} frames in total.")
        return extracted
        
    def _extract_video_metadata(self):
        """Extract metadata from the video file using external tools"""
        metadata = {}
        total_steps = 4
        current_step = 1
        
        if self.verbose:
            print(f"\nExtracting metadata from video [{current_step}/{total_steps}]: Basic info")
        
        # Basic video properties from OpenCV
        video = cv2.VideoCapture(self.video_path)
        if video.isOpened():
            width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = video.get(cv2.CAP_PROP_FPS)
            frame_count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
            video.release()
            
            # Agrega metadatos básicos del video - usar solo Exif (no XMP) para mayor compatibilidad
            metadata.update({
                'Exif.Image.ImageWidth': str(width),
                'Exif.Image.ImageLength': str(height),
                # Usar valores compatibles con todas las versiones de pyexiv2
                # No utilizar etiquetas personalizadas que pueden causar errores
            })
            # Guardar fps y frame_count para uso interno, no para aplicarlos como etiquetas
            self.video_fps = fps
            self.video_frame_count = frame_count
        
        # Get creation date
        try:
            file_time = os.path.getctime(self.video_path)
            metadata['Exif.Image.DateTime'] = datetime.fromtimestamp(file_time).strftime('%Y:%m:%d %H:%M:%S')
        except Exception as e:
            if self.verbose:
                print(f"Warning: Could not get file creation time: {str(e)}")
        
        current_step += 1
        # Extract metadata using ExifTool if available
        if HAS_EXIFTOOL:
            if self.verbose:
                print(f"Extracting metadata from video [{current_step}/{total_steps}]: Using ExifTool")
                
            try:
                # Run exiftool to extract metadata as JSON
                cmd = ["exiftool", "-j", "-G", self.video_path]
                process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                
                if process.returncode == 0:
                    exif_data = json.loads(process.stdout)[0]
                    
                    # Extract drone-specific metadata
                    if self.verbose:
                        print("Found the following metadata with ExifTool:")
                        for key, value in exif_data.items():
                            if any(x in key.lower() for x in ['gps', 'drone', 'dji', 'camera', 'lens', 'focal', 'iso', 'shutter']):
                                print(f"  {key}: {value}")
                    
                    # Extract GPS data
                    if 'GPS:GPSLatitude' in exif_data:
                        metadata['Exif.GPSInfo.GPSLatitudeRef'] = 'N' if float(exif_data.get('GPS:GPSLatitude', 0)) >= 0 else 'S'
                        metadata['Exif.GPSInfo.GPSLatitude'] = self._convert_gps_to_rational(abs(float(exif_data.get('GPS:GPSLatitude', 0))))
                    
                    if 'GPS:GPSLongitude' in exif_data:
                        metadata['Exif.GPSInfo.GPSLongitudeRef'] = 'E' if float(exif_data.get('GPS:GPSLongitude', 0)) >= 0 else 'W'
                        metadata['Exif.GPSInfo.GPSLongitude'] = self._convert_gps_to_rational(abs(float(exif_data.get('GPS:GPSLongitude', 0))))
                    
                    if 'GPS:GPSAltitude' in exif_data:
                        metadata['Exif.GPSInfo.GPSAltitudeRef'] = '0'  # Above sea level
                        altitude = float(exif_data.get('GPS:GPSAltitude', 0))
                        metadata['Exif.GPSInfo.GPSAltitude'] = f"{int(altitude*1000)}/1000"
                    
                    # Extract camera info
                    if 'EXIF:Make' in exif_data:
                        metadata['Exif.Image.Make'] = exif_data['EXIF:Make']
                    
                    if 'EXIF:Model' in exif_data:
                        metadata['Exif.Image.Model'] = exif_data['EXIF:Model']
                    
                    # Extract lens info
                    if 'EXIF:LensModel' in exif_data:
                        metadata['Exif.Photo.LensModel'] = exif_data['EXIF:LensModel']
                    
                    # Extract focal length
                    if 'EXIF:FocalLength' in exif_data:
                        focal_length = exif_data['EXIF:FocalLength']
                        if isinstance(focal_length, str) and 'mm' in focal_length:
                            focal_length = float(focal_length.replace('mm', '').strip())
                        metadata['Exif.Photo.FocalLength'] = f"{int(float(focal_length)*100)}/100"
                    
                    if 'EXIF:FocalLengthIn35mmFormat' in exif_data:
                        focal_35mm = exif_data['EXIF:FocalLengthIn35mmFormat']
                        if isinstance(focal_35mm, str) and 'mm' in focal_35mm:
                            focal_35mm = float(focal_35mm.replace('mm', '').strip())
                        metadata['Exif.Photo.FocalLengthIn35mmFilm'] = str(int(float(focal_35mm)))
                    
                    # Extract aperture
                    if 'EXIF:FNumber' in exif_data:
                        f_number = exif_data['EXIF:FNumber']
                        if isinstance(f_number, str):
                            if '/' in f_number:
                                parts = f_number.split('/')
                                f_number = float(parts[0]) / float(parts[1])
                            else:
                                f_number = float(f_number)
                        metadata['Exif.Photo.FNumber'] = f"{int(float(f_number)*10)}/10"
                    
                    # Extract ISO
                    if 'EXIF:ISO' in exif_data:
                        metadata['Exif.Photo.ISOSpeedRatings'] = str(exif_data['EXIF:ISO'])
                    
                    # Extract exposure time
                    if 'EXIF:ExposureTime' in exif_data:
                        exposure_time = exif_data['EXIF:ExposureTime']
                        if isinstance(exposure_time, str) and '/' in exposure_time:
                            parts = exposure_time.split('/')
                            exposure_time = f"{parts[0]}/{parts[1]}"
                        else:
                            exposure_time = f"1/{int(1/float(exposure_time))}"
                        metadata['Exif.Photo.ExposureTime'] = exposure_time
                    
                    # DJI-specific metadata - almacenar solo los datos necesarios, no como etiquetas EXIF
                    for key in exif_data:
                        if 'DJI' in key:
                            # Guardar información de gimbal y vuelo como atributos de clase, no como etiquetas
                            if 'Pitch' in key and not hasattr(self, 'gimbal_pitch'):
                                self.gimbal_pitch = float(exif_data[key])
                                if self.verbose:
                                    print(f"  Gimbal pitch: {self.gimbal_pitch}°")
                            elif 'Roll' in key and not hasattr(self, 'gimbal_roll'):
                                self.gimbal_roll = float(exif_data[key])
                                if self.verbose:
                                    print(f"  Gimbal roll: {self.gimbal_roll}°")
                            elif 'Yaw' in key and not hasattr(self, 'gimbal_yaw'):
                                self.gimbal_yaw = float(exif_data[key])
                                if self.verbose:
                                    print(f"  Gimbal yaw: {self.gimbal_yaw}°")
                            elif 'Speed' in key and not hasattr(self, 'flight_speed'):
                                self.flight_speed = float(exif_data[key])
                                if self.verbose:
                                    print(f"  Flight speed: {self.flight_speed}m/s")
            except Exception as e:
                if self.verbose:
                    print(f"Warning: ExifTool error: {str(e)}")
        
        current_step += 1
        # Try to extract more data with FFmpeg
        if HAS_FFMPEG and self.verbose:
            print(f"Extracting metadata from video [{current_step}/{total_steps}]: Using FFmpeg")
            try:
                probe = ffmpeg.probe(self.video_path)
                video_stream = next((stream for stream in probe['streams'] if stream['codec_type'] == 'video'), None)
                
                if video_stream:
                # Get bitrate y otras propiedades - solo para información, no para aplicar como etiquetas
                    if 'bit_rate' in video_stream:
                        self.video_bitrate = video_stream['bit_rate']
                        # Mostrar en modo verbose pero no guardar como etiqueta
                        if self.verbose:
                            print(f"  Video bitrate: {self.video_bitrate}")
                    
                    # Get codec info - solo para información
                    if 'codec_name' in video_stream:
                        self.video_codec = video_stream['codec_name']
                        if self.verbose:
                            print(f"  Video codec: {self.video_codec}")
                    
                    # Get video duration - solo para información
                    if 'duration' in video_stream:
                        self.video_duration = float(video_stream['duration'])
                        if self.verbose:
                            print(f"  Video duration: {self.video_duration:.2f} seconds")
                    
            # Get rotation - guardar como atributo de clase
                    if 'rotation' in video_stream:
                        self.video_rotation = int(video_stream['rotation'])
                        if self.verbose:
                            print(f"  Video rotation: {self.video_rotation} degrees")
                        
                        # Si la rotación es 'auto', usar la rotación del video
                        if self.rotate == 'auto':
                            print(f"Auto-rotation: Detected {self.video_rotation} degrees rotation in video metadata")
                    
                    if self.verbose:
                        print("Found the following metadata with FFmpeg:")
                        for key, value in video_stream.items():
                            print(f"  {key}: {value}")
            except Exception as e:
                if self.verbose:
                    print(f"Warning: FFmpeg error: {str(e)}")
        
        current_step += 1
        # Check if we have enough info, otherwise use defaults
        if self.verbose:
            print(f"Extracting metadata from video [{current_step}/{total_steps}]: Adding default values for missing data")
        
        # Set defaults for important values not found
        # Camera model defaults
        if 'Exif.Image.Make' not in metadata:
            if self.video_path.lower().endswith('.mp4'):
                # Try to guess from filename for DJI
                filename = os.path.basename(self.video_path).lower()
                if 'dji' in filename or 'drone' in filename or 'mavic' in filename or 'mini' in filename:
                    metadata['Exif.Image.Make'] = 'DJI'
                    if 'mini' in filename and '3' in filename:
                        metadata['Exif.Image.Model'] = 'Mini 3'
                    elif 'mini' in filename and '2' in filename:
                        metadata['Exif.Image.Model'] = 'Mini 2'
                    elif 'mavic' in filename and 'air' in filename and '2' in filename:
                        metadata['Exif.Image.Model'] = 'Mavic Air 2'
                    else:
                        metadata['Exif.Image.Model'] = 'Drone Camera'
                else:
                    metadata['Exif.Image.Make'] = 'Generic'
                    metadata['Exif.Image.Model'] = 'Video Camera'
            else:
                metadata['Exif.Image.Make'] = 'Generic'
                metadata['Exif.Image.Model'] = 'Video Camera'
        
        # Camera settings defaults for photogrammetry
        camera_settings_missing = ('Exif.Photo.FocalLength' not in metadata or 
                                  'Exif.Photo.FocalLengthIn35mmFilm' not in metadata or 
                                  'Exif.Photo.FNumber' not in metadata)
        
        if camera_settings_missing:
            # Make intelligent guesses based on video properties or camera model
            if 'Exif.Image.Model' in metadata and 'DJI' in metadata.get('Exif.Image.Make', ''):
                model = metadata['Exif.Image.Model'].lower()
                if 'mini 3' in model:
                    # DJI Mini 3 specs
                    metadata['Exif.Photo.FocalLength'] = '24/1'  # 24mm actual
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '24'  # 24mm equiv
                    metadata['Exif.Photo.FNumber'] = '28/10'  # f/2.8
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'DJI Mini 3 Pro'
                elif 'mini 2' in model:
                    # DJI Mini 2 specs
                    metadata['Exif.Photo.FocalLength'] = '24/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '24'
                    metadata['Exif.Photo.FNumber'] = '28/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'DJI Mini 2 Camera'
                elif 'mavic' in model:
                    # DJI Mavic specs (generalized)
                    metadata['Exif.Photo.FocalLength'] = '28/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '28'
                    metadata['Exif.Photo.FNumber'] = '28/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'DJI Mavic Camera'
                else:
                    # General DJI specs
                    metadata['Exif.Photo.FocalLength'] = '35/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '35'
                    metadata['Exif.Photo.FNumber'] = '28/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'DJI Drone Camera'
            else:
                # Get width and height from OpenCV if not already done
                if not ('Exif.Image.ImageWidth' in metadata and 'Exif.Image.ImageLength' in metadata):
                    video = cv2.VideoCapture(self.video_path)
                    if video.isOpened():
                        width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
                        height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
                        video.release()
                    else:
                        width, height = 1920, 1080  # Default to Full HD
                else:
                    width = int(metadata['Exif.Image.ImageWidth'])
                    height = int(metadata['Exif.Image.ImageLength'])
                
                # Approximate focal length based on resolution
                # This is very approximate but better than nothing for photogrammetry
                if width >= 3840:  # 4K
                    metadata['Exif.Photo.FocalLength'] = '35/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '35'
                    metadata['Exif.Photo.FNumber'] = '28/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'High-Resolution Camera'
                elif width >= 2700:  # 2.7K
                    metadata['Exif.Photo.FocalLength'] = '28/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '28'
                    metadata['Exif.Photo.FNumber'] = '35/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'Medium-Resolution Camera'
                else:  # 1080p or lower
                    metadata['Exif.Photo.FocalLength'] = '24/1'
                    metadata['Exif.Photo.FocalLengthIn35mmFilm'] = '24'
                    metadata['Exif.Photo.FNumber'] = '35/10'
                    metadata['Exif.Photo.ISOSpeedRatings'] = '100'
                    metadata['Exif.Photo.ExposureTime'] = '1/60'
                    if 'Exif.Photo.LensModel' not in metadata:
                        metadata['Exif.Photo.LensModel'] = 'Standard Camera'
        
            # Información de sensor - usar solo etiquetas Exif estándar
            if 'Exif.Photo.FocalLength' in metadata and 'Exif.Photo.FocalLengthIn35mmFilm' in metadata:
                # Esta información se almacena en variables de la clase, no en etiquetas personalizadas
                focal_str = metadata['Exif.Photo.FocalLength']
                if '/' in focal_str:
                    num, denom = focal_str.split('/')
                    focal_mm = float(num) / float(denom)
                else:
                    focal_mm = float(focal_str)
                
                focal_35mm = float(metadata['Exif.Photo.FocalLengthIn35mmFilm'])
                
                # Calcular crop factor para uso interno
                if focal_mm > 0 and focal_35mm > 0:
                    crop_factor = focal_35mm / focal_mm
                    # Guardar para uso interno, no como etiquetas EXIF
                    self.sensor_width = 36.0 / crop_factor
                    self.sensor_height = 24.0 / crop_factor
        
        # Print summary of metadata extracted
        if self.verbose:
            print("\nFinal metadata summary:")
            print(f"  Camera: {metadata.get('Exif.Image.Make', 'Unknown')} {metadata.get('Exif.Image.Model', 'Unknown')}")
            print(f"  Lens: {metadata.get('Exif.Photo.LensModel', 'Unknown')}")
            print(f"  Focal Length: {metadata.get('Exif.Photo.FocalLength', 'Unknown')} ({metadata.get('Exif.Photo.FocalLengthIn35mmFilm', 'Unknown')}mm equiv)")
            print(f"  Aperture: f/{float(metadata.get('Exif.Photo.FNumber', '0').split('/')[0])/float(metadata.get('Exif.Photo.FNumber', '1/1').split('/')[1])}")
            print(f"  ISO: {metadata.get('Exif.Photo.ISOSpeedRatings', 'Unknown')}")
            print(f"  Exposure: {metadata.get('Exif.Photo.ExposureTime', 'Unknown')}")
            if 'Exif.GPSInfo.GPSLatitude' in metadata:
                print(f"  GPS: {metadata.get('Exif.GPSInfo.GPSLatitudeRef', '')} {metadata.get('Exif.GPSInfo.GPSLatitude', '')}, "
                      f"{metadata.get('Exif.GPSInfo.GPSLongitudeRef', '')} {metadata.get('Exif.GPSInfo.GPSLongitude', '')}, "
                      f"Alt: {metadata.get('Exif.GPSInfo.GPSAltitude', 'Unknown')}")
            # Mostrar los datos del gimbal si están disponibles como atributos de clase
            if hasattr(self, 'gimbal_pitch') and hasattr(self, 'gimbal_roll') and hasattr(self, 'gimbal_yaw'):
                print(f"  Gimbal: Pitch {self.gimbal_pitch}°, Roll {self.gimbal_roll}°, Yaw {self.gimbal_yaw}°")
        
        return metadata
    
    def _convert_gps_to_rational(self, coord):
        """Convert GPS decimal coordinates to rational format expected by EXIF"""
        degrees = int(coord)
        minutes = int((coord - degrees) * 60)
        seconds = int(((coord - degrees) * 60 - minutes) * 60 * 100)
        
        return f"{degrees}/1 {minutes}/1 {seconds}/100"
        
    def _create_default_metadata(self, width, height, fps):
        """Create default metadata based on video properties"""
        return {
            'width': width,
            'height': height,
            'fps': fps,
            'focal_length_35mm': 35,  # 35mm equivalent focal length (approximate)
            'focal_length': 35,       # Actual focal length in mm (approximate)
            'f_number': 2.8,          # Aperture (approximate)
            'iso': 100,               # ISO (approximate)
            'exposure_time': 1/60,    # Shutter speed (approximate)
            'timestamp': datetime.now().strftime('%Y:%m:%d %H:%M:%S')
        }
        
    def _apply_metadata_to_frame(self, frame_path, video_metadata, default_metadata, timestamp):
        """Apply enhanced metadata to extracted frame"""
        if not HAS_PYEXIV2:
            return
            
        try:
            # Create timestamp for this frame - more precise with actual frame timestamp
            frame_time = datetime.now().strftime('%Y:%m:%d %H:%M:%S')
            if 'Exif.Image.DateTime' in video_metadata:
                # Si tenemos un timestamp base del video, calcular el timestamp específico del fotograma
                try:
                    base_time_str = video_metadata['Exif.Image.DateTime']
                    base_time = datetime.strptime(base_time_str, '%Y:%m:%d %H:%M:%S')
                    # Añadir el timestamp del fotograma (segundos desde el inicio)
                    frame_datetime = base_time + timedelta(seconds=timestamp)
                    frame_time = frame_datetime.strftime('%Y:%m:%d %H:%M:%S')
                except Exception as e:
                    if self.verbose:
                        print(f"  Warning: Could not calculate precise frame timestamp: {str(e)}")
                
            # Open image with pyexiv2
            img = pyexiv2.Image(frame_path)
            
            # Solo usar etiquetas EXIF estándar y bien conocidas para compatibilidad
            essential_exif = {
                'Exif.Image.DateTime': frame_time,
                'Exif.Photo.DateTimeOriginal': frame_time,  # Añadir timestamp original también
                'Exif.Photo.FocalLength': video_metadata.get('Exif.Photo.FocalLength', f"{default_metadata['focal_length']}/1"),
                'Exif.Photo.FocalLengthIn35mmFilm': video_metadata.get('Exif.Photo.FocalLengthIn35mmFilm', str(default_metadata['focal_length_35mm'])),
                'Exif.Photo.FNumber': video_metadata.get('Exif.Photo.FNumber', f"{int(default_metadata['f_number']*10)}/10"),
                'Exif.Photo.ISOSpeedRatings': video_metadata.get('Exif.Photo.ISOSpeedRatings', str(default_metadata['iso'])),
                'Exif.Photo.ExposureTime': video_metadata.get('Exif.Photo.ExposureTime', f"1/{int(1/default_metadata['exposure_time'])}")
            }
            
            # Añadir etiqueta para timestamp del fotograma en el video (en segundos)
            # Usamos un campo de comentario estándar para esto
            essential_exif['Exif.Photo.UserComment'] = f"Frame timestamp: {timestamp:.3f}s"
            
            # Añadir información de cámara
            if 'Exif.Image.Make' in video_metadata:
                essential_exif['Exif.Image.Make'] = video_metadata['Exif.Image.Make']
            if 'Exif.Image.Model' in video_metadata:
                essential_exif['Exif.Image.Model'] = video_metadata['Exif.Image.Model']
            if 'Exif.Photo.LensModel' in video_metadata:
                essential_exif['Exif.Photo.LensModel'] = video_metadata['Exif.Photo.LensModel']
            
            # Añadir dimensiones del sensor si están calculadas
            if hasattr(self, 'sensor_width') and hasattr(self, 'sensor_height'):
                # Añadir como comentario EXIF para evitar problemas de compatibilidad
                sensor_comment = f"Sensor dimensions: {self.sensor_width:.2f}mm x {self.sensor_height:.2f}mm"
                if 'Exif.Photo.UserComment' in essential_exif:
                    essential_exif['Exif.Photo.UserComment'] += f"; {sensor_comment}"
                else:
                    essential_exif['Exif.Photo.UserComment'] = sensor_comment
            
            # Añadir coordenadas GPS si están disponibles
            if all(k in video_metadata for k in ('Exif.GPSInfo.GPSLatitude', 'Exif.GPSInfo.GPSLatitudeRef', 
                                                'Exif.GPSInfo.GPSLongitude', 'Exif.GPSInfo.GPSLongitudeRef')):
                essential_exif['Exif.GPSInfo.GPSLatitude'] = video_metadata['Exif.GPSInfo.GPSLatitude']
                essential_exif['Exif.GPSInfo.GPSLatitudeRef'] = video_metadata['Exif.GPSInfo.GPSLatitudeRef']
                essential_exif['Exif.GPSInfo.GPSLongitude'] = video_metadata['Exif.GPSInfo.GPSLongitude']
                essential_exif['Exif.GPSInfo.GPSLongitudeRef'] = video_metadata['Exif.GPSInfo.GPSLongitudeRef']
                
                if 'Exif.GPSInfo.GPSAltitude' in video_metadata:
                    essential_exif['Exif.GPSInfo.GPSAltitude'] = video_metadata['Exif.GPSInfo.GPSAltitude']
                    essential_exif['Exif.GPSInfo.GPSAltitudeRef'] = video_metadata.get('Exif.GPSInfo.GPSAltitudeRef', '0')
            
            # Escribir metadatos EXIF esenciales
            img.modify_exif(essential_exif)
            
            # Add XMP metadata for Meshroom - mejorado con más datos para fotogrametría
            try:
                xmp_data = {
                    'Xmp.xmp.CreateDate': frame_time,
                    'Xmp.xmp.ModifyDate': frame_time,
                    'Xmp.photoshop.DateCreated': frame_time,
                    'Xmp.xmp.Rating': '5',  # Marcar todos los fotogramas como 5 estrellas para Meshroom
                }
                
                # Añadir datos del sensor a XMP
                if hasattr(self, 'sensor_width') and hasattr(self, 'sensor_height'):
                    xmp_data['Xmp.exif.FocalPlaneXResolution'] = str(int(self.sensor_width * 100))
                    xmp_data['Xmp.exif.FocalPlaneYResolution'] = str(int(self.sensor_height * 100))
                    xmp_data['Xmp.exif.FocalPlaneResolutionUnit'] = '3'  # centímetros
                
                # Añadir datos de gimbal a XMP como metadata específica de drones
                # Esto es clave para la fotogrametría con drones
                if hasattr(self, 'gimbal_pitch'):
                    xmp_data['Xmp.drone.GimbalPitchDegree'] = str(self.gimbal_pitch)
                if hasattr(self, 'gimbal_roll'):
                    xmp_data['Xmp.drone.GimbalRollDegree'] = str(self.gimbal_roll)
                if hasattr(self, 'gimbal_yaw'):
                    xmp_data['Xmp.drone.GimbalYawDegree'] = str(self.gimbal_yaw)
                
                # Añadir velocidad de vuelo si está disponible
                if hasattr(self, 'flight_speed'):
                    xmp_data['Xmp.drone.FlightSpeedMps'] = str(self.flight_speed)
                
                # Añadir frame timestamp como metadato XMP
                xmp_data['Xmp.video.FrameTimeSeconds'] = str(timestamp)
                
                # Añadir otros datos de telemetría disponibles
                for attr_name in dir(self):
                    if attr_name.startswith('flight_') or attr_name.startswith('drone_'):
                        if not attr_name.startswith('__') and not callable(getattr(self, attr_name)):
                            value = getattr(self, attr_name)
                            xmp_key = f'Xmp.drone.{attr_name.replace("flight_", "").replace("drone_", "").capitalize()}'
                            xmp_data[xmp_key] = str(value)
                
                img.modify_xmp(xmp_data)
            except Exception as e:
                if self.verbose:
                    print(f"  Warning: Could not apply XMP metadata: {str(e)}")
            
            # Cerrar la imagen para guardar los cambios
            img.close()
            
        except Exception as e:
            if self.verbose:
                print(f"Warning: No se pudo aplicar metadatos al fotograma: {str(e)}")
            # No relanzar la excepción para permitir que continúe el proceso
        
    def run_meshroom(self):
        """Run Meshroom on the extracted frames"""
        print(f"Running Meshroom on extracted frames...")
        
        # Construct the command
        # Meshroom expects images as positional arguments or with -i
        cmd = [
            self.meshroom_bin,
            "-i", self.temp_frames_dir
        ]
        
        # Add output project file
        project_file = os.path.join(self.output_dir, "project.mg")
        cmd.extend([project_file])
        
        # Add quality settings through pipeline preset if supported
        if self.quality != 'high':
            # Try to add quality preset, but it might not be supported in all versions
            try:
                # Use a preset appropriate for the quality setting
                if self.quality == 'low':
                    cmd.insert(1, "-p")
                    cmd.insert(2, "photogrammetryDraft")
                elif self.quality == 'medium':
                    cmd.insert(1, "-p")
                    cmd.insert(2, "photogrammetry")  # Standard preset
            except Exception as e:
                print(f"Warning: Could not set quality preset: {str(e)}")
                print("Continuing with default settings.")
            
        # Run Meshroom
        print(f"Running command: {' '.join(cmd)}")
        try:
            # Setup progress tracking
            start_time = time.time()
            
            print("\n[STEP 1/3] Starting Meshroom photogrammetry process")
            
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                bufsize=1  # Line buffered
            )
            
            # Status patterns to detect progress
            stage_pattern = re.compile(r"Processing node: (\w+)")
            percent_pattern = re.compile(r"(\d+)%")
            feature_pattern = re.compile(r"Features: (\d+)/(\d+)")
            task_pattern = re.compile(r"\[([^\]]+)\]")
            
            current_stage = "Initializing"
            current_percent = 0
            start_time = time.time()
            last_update_time = start_time
            
            # Print output in real-time with progress estimation
            for line in process.stdout:
                # Update stage if found
                stage_match = stage_pattern.search(line)
                if stage_match:
                    current_stage = stage_match.group(1)
                    print(f"\n[{time.strftime('%H:%M:%S')}] Stage: {current_stage}")
                
                # Update percent if found
                percent_match = percent_pattern.search(line)
                if percent_match:
                    new_percent = int(percent_match.group(1))
                    if new_percent != current_percent:
                        current_percent = new_percent
                        elapsed = time.time() - start_time
                        time_per_percent = elapsed / max(current_percent, 1)
                        remaining = time_per_percent * (100 - current_percent)
                        
                        # Format time remaining
                        if remaining > 3600:
                            time_str = f"{int(remaining/3600)}h {int((remaining%3600)/60)}m"
                        elif remaining > 60:
                            time_str = f"{int(remaining/60)}m {int(remaining%60)}s"
                        else:
                            time_str = f"{int(remaining)}s"
                            
                        print(f"[{current_stage}] Progress: {current_percent}% - Est. remaining: {time_str}")
                
                # Check for feature extraction progress
                feature_match = feature_pattern.search(line)
                if feature_match:
                    done = int(feature_match.group(1))
                    total = int(feature_match.group(2))
                    if total > 0:
                        percent = (done * 100) // total
                        print(f"[Feature extraction] {done}/{total} images ({percent}%)")
                
                # Check for task information
                task_match = task_pattern.search(line)
                if task_match:
                    task = task_match.group(1).strip()
                    if "error" in task.lower() or "warning" in task.lower():
                        print(f"\n[!] {line.strip()}")
                    
                # Print informative lines
                if "error" in line.lower() or "warning" in line.lower() or "exception" in line.lower():
                    print(f"\n[!] {line.strip()}")
                elif ("creating" in line.lower() or "computing" in line.lower() or 
                      "processing" in line.lower() or "starting" in line.lower()):
                    print(line.strip())
                
                # Periodically check for new cache directories
                current_time = time.time()
                if current_time - last_update_time > 30:  # Check every 30 seconds
                    self._check_output_directories()
                    last_update_time = current_time
                
            # Wait for process to complete
            process.wait()
            
            if process.returncode != 0:
                stderr = process.stderr.read()
                raise subprocess.SubprocessError(f"Meshroom failed with error: {stderr}")
            
            elapsed_time = time.time() - start_time
            hours, remainder = divmod(elapsed_time, 3600)
            minutes, seconds = divmod(remainder, 60)
            
            print("-" * 60)
            print(f"Meshroom processing completed in {int(hours)}h {int(minutes)}m {int(seconds)}s")
            print(f"End time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
            print("-" * 60)
                
        except Exception as e:
            raise RuntimeError(f"Failed to run Meshroom: {str(e)}")
    
    def _check_output_directories(self):
        """Check for Meshroom cache directories and output files"""
        cache_dir = os.path.join(self.output_dir, "MeshroomCache")
        
        if os.path.exists(cache_dir):
            stages = [d for d in os.listdir(cache_dir) if os.path.isdir(os.path.join(cache_dir, d))]
            if stages:
                print(f"\n[Output] Found {len(stages)} processing stages in MeshroomCache:")
                for stage in stages:
                    print(f"  - {stage}")
    
    def cleanup(self):
        """Clean up temporary files"""
        print(f"Cleaning up temporary files...")
        try:
            shutil.rmtree(self.temp_frames_dir)
            print(f"Temporary files removed: {self.temp_frames_dir}")
        except Exception as e:
            print(f"Warning: Could not clean up temporary files: {str(e)}")
        
    def process(self):
        """Process the video and generate 3D model"""
        try:
            # Extract frames
            extracted_count = self.extract_frames()
            
            if extracted_count == 0:
                raise ValueError("No frames were extracted from the video.")
                
            # Run Meshroom
            self.run_meshroom()
            
            # Check for output files
            print("\nLooking for output files...")
            
            # Potential locations for output files
            meshroom_cache = os.path.join(self.output_dir, "MeshroomCache")
            texturing_dir = None
            
            # Look for the Texturing directory
            if os.path.exists(meshroom_cache):
                texturing_dirs = [d for d in os.listdir(meshroom_cache) if "texturing" in d.lower()]
                if texturing_dirs:
                    # Get the most recent Texturing directory
                    texturing_base = texturing_dirs[0]
                    texturing_path = os.path.join(meshroom_cache, texturing_base)
                    
                    # Look for specific texturing run in subdirectories
                    if os.path.isdir(texturing_path):
                        subdirs = [d for d in os.listdir(texturing_path) if os.path.isdir(os.path.join(texturing_path, d))]
                        if subdirs:
                            # Sort by modification time (newest first)
                            sorted_dirs = sorted(subdirs, key=lambda d: os.path.getmtime(os.path.join(texturing_path, d)), reverse=True)
                            texturing_dir = os.path.join(texturing_path, sorted_dirs[0])
            
            # Look for model files
            output_files = []
            
            if texturing_dir and os.path.isdir(texturing_dir):
                # Look for model files in the Texturing output
                output_files = [f for f in os.listdir(texturing_dir) if f.endswith(('.obj', '.mtl', '.abc', '.ply'))]
                if output_files:
                    print(f"\nFound {len(output_files)} model files in {texturing_dir}:")
                    for file in output_files:
                        file_path = os.path.join(texturing_dir, file)
                        file_size = os.path.getsize(file_path) / (1024 * 1024)  # Size in MB
                        print(f"  - {file} ({file_size:.2f} MB)")
                    
                    # Return the main model file path
                    model_file = next((f for f in output_files if f.endswith('.obj')), None)
                    if model_file:
                        output_path = os.path.join(texturing_dir, model_file)
                        print(f"\n3D model successfully generated: {output_path}")
                        return output_path
            
            # If no specific model files found, check project file
            project_file = os.path.join(self.output_dir, "project.mg")
            if os.path.exists(project_file):
                print(f"\nMeshroom project file created: {project_file}")
                print(f"You can open this file in Meshroom UI to view the results or continue processing.")
                return project_file
            
            # If nothing specific found
            print(f"\nProcessing completed, but no specific output files were identified.")
            print(f"Check the output directory for results: {self.output_dir}")
            return self.output_dir
                
        finally:
            # Clean up temporary files
            self.cleanup()


def main():
    """Main function for command-line interface"""
    parser = argparse.ArgumentParser(description="Meshroom Video Plugin - Process videos to create 3D models")
    
    parser.add_argument("video", help="Path to input video file")
    parser.add_argument("output", help="Path to output directory")
    
    parser.add_argument("--frame-interval", type=int, default=15,
                        help="Extract a frame every N frames (default: 15)")
    parser.add_argument("--quality", choices=["low", "medium", "high"], default="high",
                        help="Quality setting for 3D model (default: high)")
    parser.add_argument("--meshroom-bin", help="Path to Meshroom binary")
    parser.add_argument("--keep-metadata", action="store_true", 
                        help="Preserve metadata from video in extracted frames (requires pyexiv2)")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Show detailed metadata information")
    parser.add_argument("--rotate", type=str, choices=["0", "90", "180", "270", "auto"], 
                        help="Rotate frames by specified degrees or 'auto' to use video metadata")
    
    args = parser.parse_args()
    
    # Convert rotate argument to appropriate format
    rotate_value = None
    if args.rotate:
        if args.rotate == "auto":
            rotate_value = "auto"
        else:
            rotate_value = int(args.rotate)
    
    try:
        plugin = MeshroomVideoPlugin(
            args.video,
            args.output,
            frame_interval=args.frame_interval,
            quality=args.quality,
            meshroom_bin=args.meshroom_bin,
            verbose=args.verbose,
            keep_metadata=args.keep_metadata,
            rotate=rotate_value
        )
        
        plugin.process()
        
    except Exception as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        sys.exit(1)
        
    sys.exit(0)
    

if __name__ == "__main__":
    main()