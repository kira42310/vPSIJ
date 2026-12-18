from concurrent import futures
from threading import Condition
from typing import Literal, Optional, Union
from datetime import timedelta, datetime
from pathlib import Path

# import os
import grpc
import socket
import subprocess
# import shutil
# import tarfile

from .job import Job
from .job_status import status
from . import updater_pb2
from . import updater_pb2_grpc

LARGE_TIMEOUT = timedelta( weeks = 12 )
rpc_client_loc = './dist/job_rpc_client'
default_base_dir = '~/vPSIJ'

class Executor:

  def __init__(self, job: Job, rpc: bool = True):
    self.job = job
    self._cv = Condition()
    self._callback = None
    self._server = grpc.server( futures.ThreadPoolExecutor( max_workers = 1 ) )
    self._state = status.new
    self._rpc = rpc
    self._server_started = False
    updater_pb2_grpc.add_UpdateServiceServicer_to_server( self.updater_servicer( self ), self._server )

  def submit( self, 
      secure_channel = False, 
      callback_address: Literal[ 'hostname', 'ip', 'custom' ] = 'hostname', 
      custom_callback_address: Optional[ str ] = None,
      custom_callback_port: Optional[ str ] = None
      ):

    # Set status to submiiting
    self.status = status.submitting

    # Make directory at local site
    # if self.job.work_directory is None:
    _working_dir = self.job.work_directory
    Path( _working_dir ).mkdir( parents = True, exist_ok = True )

    # Generate job scheduler script
    if self._rpc:
      # Formatting the host and port for start a gRPC server and information for call back to update the status
      host_port = self.format_host_port( callback_address = callback_address, custom_callback_address = custom_callback_address, custom_callback_port = custom_callback_port )
      self.job.generate_template( grpc_server = f'{host_port[0]}:{host_port[1]}', secure_channel = int( secure_channel ) )
      # Start gRPC server
      self.start_grpc_server( '[::]:' + str( host_port[1] ), secure_channel )
    else:
      self.job.generate_template( use_rpc = False )
    self.job.output_script( output_dir = _working_dir )

    # Submit job
    execute_cmd = self.job.submit_cmd + [ f"{ _working_dir }/{ self.job.script_name }" ]
    response = subprocess.run( execute_cmd, capture_output = True, text = True )
    if self.job.check_and_get_native_id_from_submit( response.stdout ):
      self.status = status.queuing
      # Do not overwrite a newer status that the job may have already written
      try:
        with open( _working_dir / 'status', 'x' ) as f:
          f.write( str( self.status.value ) )
      except FileExistsError:
        pass
    else:
      self._fail_submission()
      raise Exception( response )

  def remote_submit( self, 
      host: str, 
      username: str = None, 
      port: str = None, 
      pkey_loc: Optional[ Union[ str, Path ] ] = None, 
      data: Optional[ Union[ str, Path ] ] = None, 
      allow_agent: bool = True, 
      identity_auth: bool = True, 
      ssh_timeout: Optional[ Union[ int, float ] ] = None,
      secure_channel: bool = False,
      remote_working_dir: Optional[ str ] = None,
      callback_address: Literal[ 'hostname', 'ip', 'custom' ] = 'hostname', 
      custom_callback_address: Optional[ str ] = None,
      custom_callback_port: Optional[ str ] = None
    ):
    # arguments: host, port, username, pkey_loc, data, allow_agent, identity_auth, ssh_timeout
    # prepare parameters
    # start gRPC server
    # create directory for zip/tar
    # (notyet) copy data in the ./data directory
    # (notyet) zip/tar the directory (create new fn)
    # generate script
    # with ssh
    #   create directory with job.id
    #   transfer file to the vPSIJ or remote work directory
    #   unzip
    #   submit 
    #   check submit result
    #   

    # Set status to submiiting
    self.status = status.submitting

    # Make directory at local site
    _working_dir = self.job.work_directory
    Path( _working_dir ).mkdir( parents = True, exist_ok = True )

    # Make directory at the server side in the ~/.vPSIJ/uuid
    if remote_working_dir is None:
      _remote_dir_base = f'~/vPSIJ/{self.job.id}'
      # _remote_dir_base = f'vPSIJ/'
    else:
      _remote_dir_base = remote_working_dir + f'/vPSIJ/{self.job.id}'
      # _remote_dir_base = remote_working_dir + f'/vPSIJ/'

    # Generate job scheduler script
    if self._rpc:
      # Formatting the host and port for start a gRPC server and information for call back to update the status
      host_port = self.format_host_port( callback_address = callback_address, custom_callback_address = custom_callback_address, custom_callback_port = custom_callback_port )
      self.job.generate_template(
        grpc_server = f'{host_port[0]}:{host_port[1]}',
        secure_channel = int( secure_channel ),
        remote_dir_base = _remote_dir_base )
      # Start gRPC server
      self.start_grpc_server( '[::]:' + str( host_port[1] ), secure_channel )
    else:
      self.job.generate_template( use_rpc = False, remote_dir_base = _remote_dir_base )
    self.job.output_script( output_dir = _working_dir )

    # Create submit command at remote
    submit_cmd = f"{ ' '.join( self.job.submit_cmd ) } { _remote_dir_base }/{ self.job.script_name }"

    if username is None:
      ssh_address = host
    else:
      ssh_address = f'{ username }@{ host }'

    # Transfer scheduler script to remote
    if port is None:
      # cmd = [ 'rsync', '-auzr', _working_dir, f'{ ssh_address }:{ _remote_dir_base }' ]
      cmd = [ f'rsync -auzr { _working_dir }/ { ssh_address }:{ _remote_dir_base }/' ]
    else:
      # cmd = [ 'rsync', '-auzr', '-e', f"'ssh -p { port }'", _working_dir, f'{ ssh_address }:{ _remote_dir_base }' ]
      cmd = [ f"rsync -auzr -e 'ssh -p { port }' { _working_dir }/ { ssh_address }:{ _remote_dir_base }/" ]
    response = subprocess.run( cmd, capture_output = True, text = True, shell = True )
    if response.returncode:
      self._fail_submission()
      raise Exception( 'Scheduler script transfer failed!' )

    # Transfer data to remote site
    if data is not None:
      if port is None:
        # cmd = [ 'rsync', '-auzr', data, f'{ ssh_address }:{ _remote_dir_base }/data/' ]
        cmd = [ f'rsync -auzr { data } { ssh_address }:{ _remote_dir_base }/data/' ]
      else:
        # cmd = [ 'rsync', '-auzr', '-e', f"'ssh -p { port }'", data, f'{ ssh_address }:{ _remote_dir_base }/data/' ]
        cmd = [ f"rsync -auzr -e 'ssh -p { port }' { data } { ssh_address }:{ _remote_dir_base }/data/" ]
      response = subprocess.run( cmd, capture_output = True, text = True, shell = True )
      if response.returncode:
        self._fail_submission()
        raise Exception( 'Data transfer failed!' )

    # Start remote submission
    if port is None:
      cmd = [ f"ssh { ssh_address } '{ submit_cmd }'" ]
    else:
      cmd = [ f"ssh -p { port } { ssh_address } '{ submit_cmd }'"]
    try:
      response = subprocess.run( cmd, capture_output = True, text = True, shell = True, timeout = ssh_timeout )
    except subprocess.TimeoutExpired:
      self._fail_submission()
      raise
    if self.job.check_and_get_native_id_from_submit( response.stdout ):
      self.status = status.queuing
    else:
      self._fail_submission()
      raise Exception( response.stderr )

  def _fail_submission( self ):
    # Mark the job as failed and release the gRPC server if it was started
    self.status = status.failed
    self.stop_grpc_server()

  def wait( self, timeout: Optional[ timedelta ] = None, target_state: Optional[ status ] = None ):
    if not self._rpc:
      return self.status
    start = datetime.now()
    if not timeout:
      timeout = LARGE_TIMEOUT
    end = start + timeout

    while True:
      with self._cv:
        status = self.status

        if status.value >= status.completed.value:
          self.stop_grpc_server()
          return status
        else:
          pass

        left = end - datetime.now()
        left_seconds = left.total_seconds()
        if left_seconds <= 0:
          self.stop_grpc_server()
          return None
        self._cv.wait( left_seconds )

  # def cancel():
  #   pass

  def start_grpc_server( self, server_port: str, secure: bool = False ):
    if secure:
      self._server.add_secure_port( server_port )
    else:
      self._server.add_insecure_port( server_port )

    try:
      self._server.start()
    except BaseException:
      self._server.stop( grace = None )
      raise
    self._server_started = True

  def stop_grpc_server( self, delay = 5 ):
    if self._server_started:
      self._server.stop( grace = delay )
      self._server_started = False

  @property
  def state( self ):
    return self._state

  @state.setter
  def status( self, state ):
    with self._cv:
      crt_status = self._state
      new_status = status( state )
      if crt_status == new_status or crt_status.value > new_status.value:
        return
      self._state = new_status
      self._cv.notify_all()

  def set_RPC( self, enable: bool ):
    if self._state != status.new:
      raise Exception( 'set_RPC() must be called before the job is submitted' )
    self._rpc = enable

  def _get_hostname_port( self ):
    hostname = socket.gethostname()
    port = self._get_port( address = hostname )
    return ( hostname, port )

  def _get_ip_port( self ):
    ip = socket.gethostbyname( socket.gethostname() )
    port = self._get_port( address = ip )
    return ( ip, port )

  def _get_port( self, address = 'localhost' ):
    with socket.socket( socket.AF_INET, socket.SOCK_STREAM ) as sock:
      sock.bind( ( address, 0 ) )
      port = sock.getsockname()[1]
    return port

  def format_host_port( self,
      callback_address: Literal[ 'hostnmae', 'ip', 'custom' ] = 'hostname',
      custom_callback_address: Optional[ str ] = None,
      custom_callback_port: Optional[ str ] = None
    ):
    if callback_address == 'hostname':
      host_port = self._get_hostname_port()
    elif callback_address == 'ip':
      host_port = self._get_ip_port()
    elif callback_address == 'custom':
      if custom_callback_address == None:
        host = socket.gethostname()
      else:
        host = custom_callback_address
      if custom_callback_port == None:
        port = self._get_port( address = host )
      else:
        port = custom_callback_port
      host_port = ( host, port )
    else:
      raise Exception( "Please select the callback address by 'hostname' or 'ip' or 'custom' and provide hostname or ip address you want to use")
    return host_port

  class updater_servicer( updater_pb2_grpc.UpdateServiceServicer ):

    def __init__( self, ex ):
      self.ex = ex

    def UpdateStatus(self, request, context):
      self.ex.status = status( int( request.state ) )
      return updater_pb2.UpdateResponse( result = 'S' )

# def serve( job ):

  # server = grpc.server( futures.ThreadPoolExecutor( max_workers = 1 ) )
  # test_pb2_grpc.add_UpdateServiceServicer_to_server( executor_servicer( job ), server )
  # test_pb2_grpc.add_UpdateServiceServicer_to_server( executor_servicer(), server )
  # with socket.socket( socket.AF_INET, socket.SOCK_STREAM ) as sock:
  #   sock.bind( ( 'localhost', 0 ) )
  #   port = sock.getsockname()[1]
  # server_port = '[::]:'+port
  # server.add_insecure_port( server_port )
  # print( f'{server_port}' )
  # server.start()

  # server.stop( grace = 10 )
  # server.wait_for_termination()