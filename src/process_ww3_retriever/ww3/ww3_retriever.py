import os
import json
import datetime

import numpy as np
import pandas as pd

import xarray as xr
import wavespectra as ws

from ..cli.module_log import Logger
from ..utils import filesystem, module_s3, module_ftp
from ..utils.status_exception import StatusException
from ..utils.filesystem import tempdir


class _WW3Retriever():
    """
    Class to retrieve wave data from the WW3 model for a given time range and
    location bounds. Data is downloaded from the ARPAE FTPS server.
    """

    name = 'WW3RetrieverProcessor'

    dataset_name = 'WW3'
    variable_name = 'wave'

    # DOC: ugly asf but this is the ftp data source
    avaliable_station_ids = [145, 146, 147, 148, 149, 150]
    avaliable_station_ids_to_fileid = {1: 145, 2: 146, 3: 147, 4: 148, 5: 149, 6: 150}

    # if WW3_PROCESSOR_MODE use tempdir else use current working directory
    _tmp_data_folder = tempdir(f'{name}_tmp') if os.getenv('WW3_PROCESSOR_MODE') == "lambda" else os.path.join(os.getcwd(), f'{name}_tmp')

    def __init__(self):
        if not os.path.exists(self._tmp_data_folder):
            os.makedirs(self._tmp_data_folder)


    # REGION: [ Argument validation ] ----------------------------------------

    def argument_validation(self, **kwargs):
        """
        Validate the arguments passed to the retriever.
        """

        lat_range = kwargs.get('lat_range', None)
        long_range = kwargs.get('long_range', None)
        station_ids = kwargs.get('station_ids', None)
        time_range = kwargs.get('time_range', None)
        time_start = time_range[0] if type(time_range) in [list, tuple] else time_range
        time_end = time_range[1] if type(time_range) in [list, tuple] else None
        strict_time_range = kwargs.get('strict_time_range', False)
        out_format = kwargs.get('out_format', None)
        bucket_destination = kwargs.get('bucket_destination', None)
        out = kwargs.get('out', None)

        if lat_range is not None:
            if type(lat_range) is not list or len(lat_range) != 2:
                raise StatusException(StatusException.INVALID, 'lat_range must be a list of 2 elements')
            if type(lat_range[0]) not in [int, float] or type(lat_range[1]) not in [int, float]:
                raise StatusException(StatusException.INVALID, 'lat_range elements must be float')
            if lat_range[0] < -90 or lat_range[0] > 90 or lat_range[1] < -90 or lat_range[1] > 90:
                raise StatusException(StatusException.INVALID, 'lat_range elements must be in the range [-90, 90]')
            if lat_range[0] > lat_range[1]:
                raise StatusException(StatusException.INVALID, 'lat_range[0] must be less than lat_range[1]')
        else:
            lat_range = [-90, 90]

        if long_range is not None:
            if type(long_range) is not list or len(long_range) != 2:
                raise StatusException(StatusException.INVALID, 'long_range must be a list of 2 elements')
            if type(long_range[0]) not in [int, float] or type(long_range[1]) not in [int, float]:
                raise StatusException(StatusException.INVALID, 'long_range elements must be float')
            if long_range[0] < -180 or long_range[0] > 180 or long_range[1] < -180 or long_range[1] > 180:
                raise StatusException(StatusException.INVALID, 'long_range elements must be in the range [-180, 180]')
            if long_range[0] > long_range[1]:
                raise StatusException(StatusException.INVALID, 'long_range[0] must be less than long_range[1]')
        else:
            long_range = [-180, 180]

        if station_ids is not None:
            if type(station_ids) is not list:
                raise StatusException(StatusException.INVALID, 'station_ids must be a list of station IDs')
            if any(not isinstance(station_id, (int, float)) for station_id in station_ids):
                raise StatusException(StatusException.INVALID, 'station_ids must be a list of floats or integers')
            station_ids = [int(station_id) for station_id in station_ids]
            if any(station_id not in self.avaliable_station_ids for station_id in station_ids):
                raise StatusException(StatusException.INVALID, f'station_ids must be in {self.avaliable_station_ids}')
        else:
            station_ids = list(self.avaliable_station_ids)
        if len(station_ids) == 0:
            station_ids = list(self.avaliable_station_ids)

        if time_start is None:
            raise StatusException(StatusException.INVALID, 'Cannot process without a time valued')
        if type(time_start) is not str:
            raise StatusException(StatusException.INVALID, 'time_start must be a string')
        try:
            time_start = datetime.datetime.fromisoformat(time_start)
        except ValueError:
            raise StatusException(StatusException.INVALID, 'time_start must be a valid datetime iso-format string')

        if time_end is not None:
            if type(time_end) is not str:
                raise StatusException(StatusException.INVALID, 'time_end must be a string')
            try:
                time_end = datetime.datetime.fromisoformat(time_end)
            except ValueError:
                raise StatusException(StatusException.INVALID, 'time_end must be a valid datetime iso-format string')
            if time_start > time_end:
                raise StatusException(StatusException.INVALID, 'time_start must be less than time_end')

        # DOC: round to hour
        time_start = time_start.replace(minute=0, second=0, microsecond=0)
        time_end = time_end.replace(minute=0, second=0, microsecond=0) if time_end is not None else time_start + datetime.timedelta(hours=1)
        if time_start == time_end:
            time_end = time_start + datetime.timedelta(hours=1)

        if strict_time_range is not None:
            if type(strict_time_range) is not bool:
                raise StatusException(StatusException.INVALID, 'strict_time_range must be a boolean')

        if out_format is not None:
            if type(out_format) is not str:
                raise StatusException(StatusException.INVALID, 'out_format must be a string or null')
            if out_format not in ['geojson', 'dataframe']:
                raise StatusException(StatusException.INVALID, 'out_format must be one of ["geojson", "dataframe"]')

        if bucket_destination is not None:
            if type(bucket_destination) is not str:
                raise StatusException(StatusException.INVALID, 'bucket_destination must be a string')
            if not bucket_destination.startswith('s3://'):
                raise StatusException(StatusException.INVALID, 'bucket_destination must start with "s3://"')

        if out is not None:
            if type(out) is not str:
                raise StatusException(StatusException.INVALID, 'out must be a string')
            dirname, _ = os.path.split(out)
            if dirname != '' and not os.path.exists(dirname):
                os.makedirs(dirname)

        return {
            'lat_range': lat_range,
            'long_range': long_range,
            'station_ids': station_ids,
            'time_start': time_start,
            'time_end': time_end,
            'strict_time_range': strict_time_range,
            'out_format': out_format,
            'bucket_destination': bucket_destination,
            'out': out,
        }


    # REGION: [ Data retrieval ] ---------------------------------------------

    def retrieve_data(self, long_range, lat_range, time_start, time_end, station_ids=None):
        """
        Retrieve data from the WW3 model for the given time range and location
        bounds. Downloads spectra files from the ARPAE FTPS server and builds
        per-site time series dataframes.
        """
        Logger.debug(f'WW3 - Retrieving data for lat_range: {lat_range}, long_range: {long_range}, time_start: {time_start}, time_end: {time_end}, station_ids: {station_ids}')

        # DOC: List of requested dates
        requested_dates = pd.date_range(start=time_start.date(), end=time_end.date(), freq='D').to_pydatetime().tolist()

        # DOC: Connect to the FTP server (lazily)
        ftps = None

        def get_date_dataset_local_path(rd):
            return os.path.join(self._tmp_data_folder, f'{self.dataset_name}__{rd.isoformat()}.nc')

        date_dataset_local_paths = {
            rd: get_date_dataset_local_path(rd.date())
            for rd in requested_dates
        }

        try:
            # DOC: Process each requested date
            for requested_date, filepath in date_dataset_local_paths.items():

                if filepath is not None and os.path.exists(filepath):
                    Logger.debug(f'WW3 - Dataset {requested_date} already present locally, skipping download')
                    continue

                # DOC: Connect to the FTP server if not already connected
                if ftps is None:
                    ftps = module_ftp.ftp_connect(
                        host=os.environ['FTPS_ARPAE_HOST'],
                        user=os.environ['FTPS_ARPAE_USERNAME'],
                        password=os.environ['FTPS_ARPAE_PASSWORD']
                    )

                # DOC: Gather and build from FTP
                ftp_date_filepaths = [
                    os.path.join(requested_date.strftime('%Y%m%d'), f'ww3.DIRECTED{fid}_{requested_date.year}_spec.nc')
                    for fid in self.avaliable_station_ids_to_fileid.keys()
                ]
                ftp_date_filepath_exist = [module_ftp.ftp_exists_path_mlsd(ftps, ftp_date_filepath) for ftp_date_filepath in ftp_date_filepaths]
                if not all(ftp_date_filepath_exist):
                    raise StatusException(StatusException.SKIPPED, f'WW3 - Not all files for date {requested_date} are available in FTP server: {ftp_date_filepaths}')

                date_filepaths = []
                for ftp_date_filepath in ftp_date_filepaths:
                    fp = module_ftp.ftp_download(ftps, ftp_date_filepath, local_dir=os.path.join(self._tmp_data_folder, requested_date.isoformat()))
                    date_filepaths.append(fp)
                if not all(os.path.exists(fp) for fp in date_filepaths):
                    raise StatusException(StatusException.ERROR, f'WW3 - Not all files for date {requested_date} were downloaded successfully: {date_filepaths}')

                # DOC: Combine all files into a single xarray dataset related to the requested date
                datasets = [ws.read_ww3(dp) for dp in date_filepaths]
                ds = xr.concat(datasets, dim="site")
                ds = ds.sel(time=ds.time.dt.date == requested_date.date())

                # DOC: Save the dataset locally
                ds.to_netcdf(filepath)

                if not os.path.exists(filepath):
                    raise StatusException(StatusException.ERROR, f'WW3 - Error retrieving data for date {requested_date}')

        finally:
            # DOC: Close the FTP connection
            if ftps is not None:
                module_ftp.ftp_close(ftps)

        Logger.debug(f"WW3 - Requested date - dataset paths: {date_dataset_local_paths}")

        # DOC: For each site, for each requested date, retrieve the data
        site_dfs = dict()
        for rd, fp in date_dataset_local_paths.items():
            ds_date = ws.read_ww3(fp).sel(time=slice(time_start, time_end))
            for sid in station_ids:
                ds_site = ds_date.sel(site=sid)
                lon, lat = ds_site.lon.values.item(), ds_site.lat.values.item()
                if not (lat_range[0] <= lat <= lat_range[1] and long_range[0] <= lon <= long_range[1]):
                    Logger.warning(f'WW3 - Site {sid} with coordinates ({lon}, {lat}) is outside the requested range {lat_range}, {long_range}. Skipping.')
                    continue
                hs = ds_site.spec.hs()
                dp = ds_site.spec.dp()
                site_df = pd.DataFrame({
                    "time": ds_date.time.values,
                    "wave_height": hs.values,
                    "wave_direction": dp.values,
                    "lon": lon,
                    "lat": lat,
                })

                site_dfs[sid] = site_df if sid not in site_dfs else pd.concat([site_dfs[sid], site_df]).drop_duplicates(subset=['time'], keep='last').reset_index(drop=True)
                site_dfs[sid] = site_dfs[sid].sort_values(by='time').reset_index(drop=True)

        if len(site_dfs) == 0:
            return site_dfs

        # DOC: ensure all sites have same dimensions
        max_length = max(len(df) for df in site_dfs.values())
        if any(len(df) != max_length for df in site_dfs.values()):
            raise StatusException(StatusException.ERROR, 'WW3 - Not all sites have the same number of time steps. Please check the data availability for the requested time range.')

        return site_dfs


    # REGION: [ Output formatting ] ------------------------------------------

    def site_dfs_2_feature_collection(self, site_dfs, mode=None):
        """
        Convert site dataframes to a GeoJSON feature collection. Each feature is
        a site.

        mode 'dict' (default): wave = { time, wave_height, wave_direction }
        mode 'tuple': wave = (time, wave_height, wave_direction)
        mode 'h_only': wave_height = (time, wave_height)
        """

        mode = 'dict' if mode is None else mode
        if mode not in ('tuple', 'dict', 'h_only'):
            raise StatusException(StatusException.INVALID, f'WW3 - Invalid mode {mode}, must be None, "tuple", "dict" or "h_only"')

        mode_dict = lambda df: df[['time', 'wave_height', 'wave_direction']].to_dict(orient='records')
        mode_tuple = lambda df: [[row['time'], row['wave_height'], row['wave_direction']] for _, row in df.iterrows()]
        mode_h_only = lambda df: [[row['time'], row['wave_height']] for _, row in df.iterrows()]
        encode_var_by_mode = dict(tuple=mode_tuple, dict=mode_dict, h_only=mode_h_only)[mode]
        variable_name_by_mode = dict(tuple=self.variable_name, dict=self.variable_name, h_only='wave_height')[mode]

        features = []
        for sid, df in site_dfs.items():
            df['time'] = df['time'].apply(lambda x: x.isoformat() if isinstance(x, datetime.datetime) else x)
            properties = {
                'station_id': sid,
                variable_name_by_mode: encode_var_by_mode(df)
            }
            feature = {
                'type': 'Feature',
                'id': str(sid),
                'geometry': {
                    'type': 'Point',
                    'coordinates': [df['lon'].iloc[0], df['lat'].iloc[0]]
                },
                'properties': properties
            }
            features.append(feature)

        feature_collection = {
            'type': 'FeatureCollection',
            'features': features,
            "metadata": {
                "field": [
                    {
                        "@name": variable_name_by_mode,
                        "@alias": variable_name_by_mode,
                        "@unit": "m",
                        "@type": "tidal"
                    }
                ]
            },
            "crs": {
                "type": "name",
                "properties": {
                    "name": "urn:ogc:def:crs:OGC:1.3:CRS84"
                }
            }
        }

        time_value_by_mode = dict(
            tuple=lambda fc: fc['features'][0]['properties'][variable_name_by_mode][0][0],
            dict=lambda fc: fc['features'][0]['properties'][variable_name_by_mode][0]['time'],
            h_only=lambda fc: fc['features'][0]['properties'][variable_name_by_mode][0][0]
        )
        time_value = time_value_by_mode[mode](feature_collection)
        timestamp_geojson_filename = filesystem.normpath(f'{self.dataset_name}__{variable_name_by_mode}__{time_value}.geojson')
        timestamp_geojson_filepath = os.path.join(self._tmp_data_folder, timestamp_geojson_filename)
        with open(timestamp_geojson_filepath, 'w') as f:
            json.dump(feature_collection, f, indent=4)

        return feature_collection, timestamp_geojson_filepath


    # REGION: [ Run ] --------------------------------------------------------

    def run(
        self,
        lat_range=None,
        long_range=None,
        station_ids=None,
        time_range=None,
        strict_time_range=False,
        out_format=None,
        bucket_destination=None,
        out=None,
        **kwargs
    ):
        """
        Run the WW3 Wave Retriever.
        """

        try:

            # DOC: Validate the arguments
            validated_args = self.argument_validation(
                lat_range=lat_range,
                long_range=long_range,
                station_ids=station_ids,
                time_range=time_range,
                strict_time_range=strict_time_range,
                out_format=out_format,
                bucket_destination=bucket_destination,
                out=out,
            )
            lat_range = validated_args['lat_range']
            long_range = validated_args['long_range']
            station_ids = validated_args['station_ids']
            time_start = validated_args['time_start']
            time_end = validated_args['time_end']
            out_format = validated_args['out_format']
            bucket_destination = validated_args['bucket_destination']
            out = validated_args['out']
            Logger.debug(f"Running WW3 Retriever with parameters: {validated_args}")

            # DOC: Retrieve data from the WW3 model
            sites_dataframes = self.retrieve_data(long_range, lat_range, time_start, time_end, station_ids)
            if len(sites_dataframes) == 0:
                raise StatusException(StatusException.SKIPPED, 'No data available for the requested range')

            # DOC: Each station dataframes becomes a GeoJSON feature collection
            feature_collection, timestamp_geojson_filepath = self.site_dfs_2_feature_collection(sites_dataframes, mode='dict')

            # DOC: Upload to S3 if a bucket destination is provided
            timestamp_geojson_s3_uri = None
            if bucket_destination is not None:
                timestamp_geojson_s3_uri = f'{bucket_destination}/{os.path.basename(timestamp_geojson_filepath)}'
                upload_status = module_s3.s3_upload(timestamp_geojson_filepath, timestamp_geojson_s3_uri)
                if not upload_status:
                    raise StatusException(StatusException.ERROR, f"Failed to upload data to bucket {timestamp_geojson_s3_uri}")
                Logger.debug(f"Data stored in bucket: {timestamp_geojson_s3_uri}")

            # DOC: Format output data if requested
            out_data = dict()
            if out_format is not None:
                if out_format == 'dataframe':
                    out_dataset = {sid: df.to_dict(orient='records') for sid, df in sites_dataframes.items()}
                    out_data = {'data': out_dataset, 'out_format': 'dataframe'}
                else:
                    out_data = {'data': feature_collection, 'out_format': 'geojson'}
                if out is not None:
                    with open(out, 'w') as f:
                        json.dump(out_data['data'], f)
                    Logger.debug(f"Output written to {out}")

            # DOC: Prepare outputs
            outputs = {
                'status': 'OK',
                **({'s3_uri': timestamp_geojson_s3_uri} if timestamp_geojson_s3_uri is not None else {}),
                **({'filepath': out} if out is not None else {}),
                **out_data
            }
            Logger.debug("Outputs prepared")

            # DOC: Clean up temporary data folder
            filesystem.garbage_folders(self._tmp_data_folder)
            Logger.debug(f'Cleaned up temporary data folder: {self._tmp_data_folder}')

            return outputs

        except Exception as ex:
            filesystem.garbage_folders(self._tmp_data_folder)
            Logger.debug(f'Cleaned up temporary data folder: {self._tmp_data_folder} before raising exception')
            raise ex
